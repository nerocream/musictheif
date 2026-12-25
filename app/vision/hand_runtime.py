"""Minimal synchronous binding for the pinned Windows MediaPipe Tasks C library.

ABI from MediaPipe 0.10.32 (The MediaPipe Authors, Apache-2.0, see
models/MediaPipe/LICENSE). Only the hand video task is needed here. Use the
verified DLL directly so the app has no plotting, sound or extra CV dependencies.
Independent stills use IMAGE mode. Video trackers belong to a single camera view.
"""
from contextlib import contextmanager
import ctypes as c

import numpy as np

from engine import bundle


class _Base(c.Structure):
    _fields_ = [('model', c.c_char_p), ('length', c.c_uint),
                ('path', c.c_char_p), ('delegate', c.c_int)]


class _Options(c.Structure):
    _fields_ = [('base', _Base), ('mode', c.c_int), ('hands', c.c_int),
                ('detection', c.c_float), ('presence', c.c_float),
                ('tracking', c.c_float), ('callback', c.c_void_p)]


class _Category(c.Structure):
    _fields_ = [('index', c.c_int), ('score', c.c_float), ('name', c.c_char_p),
                ('display_name', c.c_char_p)]


class _Point(c.Structure):
    _fields_ = [('x', c.c_float), ('y', c.c_float), ('z', c.c_float),
                ('has_visibility', c.c_bool), ('visibility', c.c_float),
                ('has_presence', c.c_bool), ('presence', c.c_float),
                ('name', c.c_char_p)]


class _Tags(c.Structure):
    _fields_ = [('items', c.POINTER(_Category)), ('count', c.c_uint32)]


class _Points(c.Structure):
    _fields_ = [('items', c.POINTER(_Point)), ('count', c.c_uint32)]


class _Result(c.Structure):
    _fields_ = [('tags', c.POINTER(_Tags)), ('tag_count', c.c_uint32),
                ('points', c.POINTER(_Points)), ('point_count', c.c_uint32),
                ('world', c.POINTER(_Points)), ('world_count', c.c_uint32)]


class Runtime:
    """Hold verified model bytes for all tracker lifetimes, including Unicode installs."""
    def __init__(self):
        path = bundle('mediapipe')
        self.model = (path/'hand_landmarker.task').read_bytes()
        dll = c.CDLL(str(path/'libmediapipe.dll'))
        ptr, integer = c.c_void_p, c.c_int
        def bind(name, args, status=True):
            fn = getattr(dll, 'Mp'+name)
            fn.argtypes = args + ([c.POINTER(c.c_char_p)] if status else [])
            fn.restype = integer if status else None
            return fn
        self.free_error = bind('ErrorFree', [ptr], False)
        self.image = bind('ImageCreateFromUint8Data',
                          [integer, integer, integer, ptr, integer, c.POINTER(ptr)])
        self.free_image = bind('ImageFree', [ptr], False)
        self.create = bind('HandLandmarkerCreate', [c.POINTER(_Options), c.POINTER(ptr)])
        self.close = bind('HandLandmarkerClose', [ptr])
        self.detect = bind('HandLandmarkerDetectForVideo',
                           [ptr, ptr, ptr, c.c_int64, c.POINTER(_Result)])
        self.still = bind('HandLandmarkerDetectImage', [ptr, ptr, ptr, c.POINTER(_Result)])
        self.free_result = bind('HandLandmarkerCloseResult', [c.POINTER(_Result)], False)

    def call(self, fn, *args):
        error = c.c_char_p()
        status = fn(*args, c.byref(error))
        try:
            if status:
                raise RuntimeError(f'MediaPipe {fn.__name__} failed ({status})')
        finally:
            if error:
                self.free_error(error)

    @contextmanager
    def tracker(self, *, stills=False):
        # Independent samples must not inherit a previous shot's tracking state.
        mode = 1 if stills else 2
        options = _Options(_Base(self.model, len(self.model), None, 0), mode, 2, .32, .38, .42, None)
        handle = c.c_void_p()
        self.call(self.create, c.byref(options), c.byref(handle))
        try:
            if stills:
                yield lambda rgb: self._locate(handle, rgb, None)
            else:
                yield lambda rgb, ms: self._locate(handle, rgb, ms)
        finally:
            self.call(self.close, handle)

    def _locate(self, handle, rgb, ms):
        if (rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8 or
                not rgb.flags.c_contiguous or not 0 < rgb.size < 2**31):
            raise ValueError('手部识别需要连续的 RGB 画面。')
        image, result = c.c_void_p(), _Result()
        h,w = rgb.shape[:2]
        self.call(self.image, 1, w, h, rgb.ctypes.data, rgb.size, c.byref(image))
        try:
            if ms is None:
                self.call(self.still, handle, image, None, c.byref(result))
            else:
                self.call(self.detect, handle, image, None, ms, c.byref(result))
            try:
                out = {}
                for i in range(min(result.point_count, result.tag_count, 2)):
                    tags, points = result.tags[i], result.points[i]
                    if not tags.count or points.count != 21:
                        continue
                    tag = tags.items[0]
                    if tag.name not in (b'Left', b'Right') or not 0 < tag.score <= 1:
                        continue
                    side = int(tag.name == b'Right')
                    if side not in out or tag.score > out[side][0]:
                        xy = [(points.items[k].x, points.items[k].y) for k in (4,8,12,16,20)]
                        out[side] = tag.score, xy
                return out
            finally:
                self.free_result(c.byref(result))
        finally:
            self.free_image(image)
