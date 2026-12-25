"""Local hardware hints. Never change system settings or reduce musical evidence."""
import os


def memory_tight(minimum_mib=768):
    """Keep independent jobs apart when Windows has little headroom."""
    if os.name!='nt':
        return False
    import ctypes as c
    class Memory(c.Structure):
        _fields_=[('length',c.c_uint32),('load',c.c_uint32)]+[
            (name,c.c_uint64) for name in ('physical','available','commit','free_commit',
                                            'virtual','free_virtual','extended')]
    stats=Memory()
    stats.length=c.sizeof(stats)
    if not c.windll.kernel32.GlobalMemoryStatusEx(c.byref(stats)):
        return False
    # Both counters are in bytes. CPU-only DuET needs more headroom during
    # composition than a bounded video queue or a handful of fingertips.
    return (stats.available < minimum_mib*(1<<20) or
            stats.free_commit < (minimum_mib+768)*(1<<20))


def cores():
    return max(1,os.cpu_count() or 1)


def threads(device):
    # Leave compute capacity for music playback, UI, video and other programs.
    return min(2 if device=='cuda' else 3, max(1, cores()-1))
