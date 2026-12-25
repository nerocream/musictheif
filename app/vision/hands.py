"""On-device fingertip tracking with bounded image buffers and a fixed video clock."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import math
import os
import time

import cv2
import numpy as np

from engine import executable
from compute import memory_tight
from .hand_runtime import Runtime
from .video import frames, camera_at, in_hand_range

HZ = 30
WARMUP = HZ


@dataclass
class Track:
    xy: np.ndarray            # frames x 10 fingertips x (white keys, key depth)
    confidence: np.ndarray    # frames x (left, right)
    summary: dict


class View:
    """Normalize camera orientation before running the handedness classifier."""
    def __init__(self, cal):
        self.size = w,h = cal['width'],cal['height']
        points = np.asarray(cal['corners'], dtype=float)
        if (points.shape != (4,2) or not np.isfinite(points).all()
                or not cv2.isContourConvex(np.float32(points))):
            raise ValueError('键盘边界不可靠。')
        dx = points[[1,2],0].mean() - points[[0,3],0].mean()
        dy = points[2:,1].mean() - points[:2,1].mean()
        if abs(dx) < 52 or abs(dy) < 20:
            raise ValueError('键盘视角过窄。')
        self.flip = (-1 if dx < 0 and dy < 0 else 1 if dx < 0 else 0 if dy < 0 else None)
        if dx < 0:
            points[:,0] = w-1-points[:,0]
        if dy < 0:
            points[:,1] = h-1-points[:,1]
        top = max(0, int(points[:,1].min()-.65*abs(dy)))
        bottom = min(h, int(points[:,1].max()+1.65*abs(dy)))
        if bottom-top < 32:
            raise ValueError('无法获得演奏者的手部区域。')
        self.band = (h-bottom,h-top) if dy < 0 else (top,bottom)
        self.origin = top
        self.matrix = cv2.getPerspectiveTransform(
            np.float32(points), np.float32([[0,0],[52,0],[52,1],[0,1]]))

    def project(self, found):
        w,_ = self.size
        h = self.band[1]-self.band[0]
        xy = np.full((2,5,2), np.nan, dtype=np.float32)
        conf = np.zeros(2, dtype=float)
        for side,(score,points) in found.items():
            xy[side] = [(x*w, y*h+self.origin) for x,y in points]
            conf[side] = score
        xy = cv2.perspectiveTransform(xy.reshape(1,10,2), self.matrix).reshape(10,2)
        return xy,conf


def _slice(runtime, video, binary, cal, views, band, start, end, cancel):
    """A fresh tracker per camera. Discard the overlap before merging partitions."""
    warm = max(0, start-WARMUP)
    count = None if end is None else end-warm
    data, scores = [], []
    with frames(video, (cal['width'],cal['height']), binary=binary, fps=HZ,
                rgb_band=band, first_frame=warm, limit=count) as stream:
        from itertools import groupby
        def camera(pair):
            t=pair[0]/HZ
            if not in_hand_range(cal.get('hand_ranges_s'),t):
                return None
            return camera_at(cal, t).get('start_s',0.)
        for key, group in groupby(enumerate(stream, warm), key=camera):
            if key is None:
                for i,_ in group:
                    if cancel is not None and cancel.is_set():
                        return None
                    if i>=start:
                        data.append(np.full((10,2),np.nan,np.float32))
                        scores.append((0.,0.))
                continue
            view = views[key]
            y0,y1 = (k-band[0] for k in view.band)
            with runtime.tracker() as detect:
                for i,frame in group:
                    if cancel is not None and cancel.is_set():
                        return None
                    rgb = frame[y0:y1]
                    if view.flip is not None:
                        rgb = cv2.flip(rgb, view.flip)
                    result = detect(rgb, round(i*1000/HZ))
                    if i >= start:
                        xy,conf = view.project(result)
                        data.append(xy)
                        scores.append(conf)
    return (np.asarray(data, dtype=np.float32).reshape(-1,10,2),
            np.asarray(scores, dtype=float).reshape(-1,2))


def capacity(seconds, device, size):
    cores = os.cpu_count() or 1
    if not seconds or seconds < 12 or cores < 8:
        return 1
    # Leave CPU room for the main transcription and limit concurrent full frames.
    cpu = max(1, cores // (5 if device=='cuda' else 8))
    memory = max(1, (32<<20)//max(1,math.prod(size)))
    return min(cpu, memory, 3, max(1, int(seconds//6)))


def track(video, cal, seconds=None, device='cpu', cancel=None, *, workers=None):
    started = time.perf_counter()
    views = {c.get('start_s',0.): View(c) for c in cal.get('segments') or [cal]}
    band = min(v.band[0] for v in views.values()), max(v.band[1] for v in views.values())
    runtime = Runtime()
    binary = executable('ffmpeg')
    n = workers or capacity(seconds, device, (cal['width'],cal['height']))
    # The estimated duration sets only the cut points. Always read the last piece
    # through EOF, including videos paired with a shorter MIDI performance.
    cuts = [round((seconds or 0)*HZ*i/n) for i in range(n)] + [None]
    def run(i):
        return _slice(runtime, video, binary, cal, views, band, cuts[i], cuts[i+1], cancel)
    parallel=min(n,1 if memory_tight(512) else 2 if memory_tight(896) else 3)
    if parallel == 1:
        parts = [run(i) for i in range(n)]
    else:
        with ThreadPoolExecutor(parallel, thread_name_prefix='hands') as pool:
            parts = list(pool.map(run,range(n)))
    if any(p is None for p in parts):
        return None
    for i,part in enumerate(parts[1:],1):
        if len(part[0]) and len(parts[i-1][0]) != cuts[i]-cuts[i-1]:
            raise ValueError('手部轨迹分段不连续。')
    xy,conf = (np.concatenate(a) for a in zip(*parts))
    seen = int((conf>0).any(axis=1).sum())
    summary = dict(status='ready' if seen else 'no_hands', fps=HZ, workers=parallel, partitions=n,
                   frames=len(xy), tracked_frames=seen, cameras=len(views),
                   elapsed_s=round(time.perf_counter()-started,2))
    return Track(xy,conf,summary)
