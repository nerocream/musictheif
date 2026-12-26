"""Read the Windows multimedia endpoint used by FluidSynth WASAPI.

Only the playback worker probes the route. Never cache a COM object across
threads or change a device, a mixer level or a user's default output.
"""
import ctypes as c
import sys
from uuid import UUID


def _method(obj, slot, *types):
    table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p))).contents
    return c.WINFUNCTYPE(c.c_long, c.c_void_p, *types)(table[slot])


def _guid(value):
    return (c.c_ubyte * 16).from_buffer_copy(UUID(value).bytes_le)


_ENUMERATOR = _guid('bcde0395-e52f-467c-8e3d-c4579291692e')
_IID_ENUMERATOR = _guid('a95664d2-9614-4f35-a746-de8db63617e6')


_ENDPOINT_VOLUME = _guid('5cdf2c82-841e-4546-9722-0cf74078229a')
_SESSION_MANAGER = _guid('bfa971f1-4d5e-40bb-935e-967039bfbee4')


def _muted(interface, mute_slot, level_slot):
    muted, level = c.c_int(), c.c_float()
    get_mute = _method(interface, mute_slot, c.POINTER(c.c_int))
    if get_mute(interface, c.byref(muted)) >= 0 and muted.value:
        return True
    get_level = _method(interface, level_slot, c.POINTER(c.c_float))
    return get_level(interface, c.byref(level)) >= 0 and level.value == 0.


def _mixer(device):
    # Query only the endpoint and this process's own default audio session.
    master, manager, session = c.c_void_p(), c.c_void_p(), c.c_void_p()
    activate = _method(device, 3, c.c_void_p, c.c_uint, c.c_void_p, c.POINTER(c.c_void_p))
    try:
        if activate(device, _ENDPOINT_VOLUME, 1, None, c.byref(master)) >= 0:
            if _muted(master, 15, 9):  # IAudioEndpointVolume
                return 'Windows 当前输出设备已静音或音量为零，请检查系统音量。'
        if activate(device, _SESSION_MANAGER, 1, None, c.byref(manager)) >= 0:
            volume = _method(manager, 4, c.c_void_p, c.c_uint, c.POINTER(c.c_void_p))
            if volume(manager, None, 0, c.byref(session)) >= 0 and _muted(session, 6, 4):
                return '本应用已静音或音量为零，请检查 Windows 音量合成器。'
    finally:
        for obj in (session, manager, master):
            if obj:
                _method(obj, 2)(obj)
    return None


def _read_output(check_mixer):
    if sys.platform != 'win32':
        return None
    enum, device, name = c.c_void_p(), c.c_void_p(), c.c_void_p()
    initialized = False
    try:
        ole = c.windll.ole32
        result = ole.CoInitializeEx(None, 0)
        # A Qt thread may already have initialized a different apartment.
        if result < 0 and result != -2147417850:  # RPC_E_CHANGED_MODE
            return None
        initialized = result >= 0
        if ole.CoCreateInstance(_ENUMERATOR, None, 1, _IID_ENUMERATOR, c.byref(enum)) < 0:
            return None
        # IMMDeviceEnumerator::GetDefaultAudioEndpoint(eRender, eMultimedia)
        get_default = _method(enum, 4, c.c_int, c.c_int, c.POINTER(c.c_void_p))
        if get_default(enum, 0, 1, c.byref(device)) < 0:
            return None
        if check_mixer:
            return _mixer(device)
        get_id = _method(device, 5, c.POINTER(c.c_void_p))
        if get_id(device, c.byref(name)) >= 0 and name:
            return c.wstring_at(name)
    except (OSError, AttributeError, ValueError):
        return None
    finally:
        if name:
            ole.CoTaskMemFree(name)
        for obj in (device, enum):
            if obj:
                _method(obj, 2)(obj)  # IUnknown::Release
        if initialized:
            ole.CoUninitialize()
    return None


def default_output():
    """Return an opaque route ID, or None if the optional probe is unavailable."""
    return _read_output(False)


def mixer_warning():
    """Only called for a live stream. An unavailable mixer is not a failure."""
    return _read_output(True)
