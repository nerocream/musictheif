"""Read PE icon bytes as data, without running the programs being checked."""
from pathlib import Path
import ctypes as c
import hashlib
import struct


def ico_images(icon):
    raw=Path(icon).read_bytes()
    reserved,kind,n=struct.unpack_from('<HHH',raw)
    if (reserved,kind)!=(0,1) or n<1:raise ValueError('Invalid icon directory')
    images=[]
    for i in range(n):
        size,offset=struct.unpack_from('<II',raw,6+16*i+8)
        if not size or offset+size>len(raw):raise ValueError('Invalid icon size')
        images.append(hashlib.sha256(raw[offset:offset+size]).hexdigest())
    return sorted(images)


def embedded_images(exe):
    k=c.WinDLL('kernel32',use_last_error=True)
    ptr=c.c_void_p
    callback_type=c.WINFUNCTYPE(c.c_int,ptr,ptr,ptr,c.c_ssize_t)
    def func(name,restype,*args):
        f=getattr(k,name)
        f.restype=restype
        f.argtypes=args
        return f
    load=func('LoadLibraryExW',ptr,c.c_wchar_p,ptr,c.c_uint)
    free=func('FreeLibrary',c.c_int,ptr)
    names=func('EnumResourceNamesW',c.c_int,ptr,ptr,callback_type,c.c_ssize_t)
    find=func('FindResourceW',ptr,ptr,ptr,ptr)
    size=func('SizeofResource',c.c_uint,ptr,ptr)
    access=func('LoadResource',ptr,ptr,ptr)
    lock=func('LockResource',ptr,ptr)
    module=load(str(Path(exe).resolve()),None,0x22)  # DATAFILE + IMAGE_RESOURCE
    if not module:raise c.WinError(c.get_last_error())
    try:
        ids=[]
        @callback_type
        def collect(_m,_kind,name,_p):
            ids.append(name)
            return 1
        if not names(module,3,collect,0):raise c.WinError(c.get_last_error())
        result=[]
        for i in ids:
            r=find(module,i,3)
            if not r:raise c.WinError(c.get_last_error())
            n=size(module,r)
            addr=lock(access(module,r))
            if not addr or not n:raise ValueError('Empty icon resource')
            result.append(hashlib.sha256(c.string_at(addr,n)).hexdigest())
        return sorted(result)
    finally:free(module)


def check_icons(icon,*executables):
    expected=ico_images(icon)
    for exe in executables:
        if expected!=embedded_images(exe):
            raise ValueError('An embedded icon differs from the approved original.')
    print(f'Checked all {len(expected)} original icon images in {len(executables)} PE files')
