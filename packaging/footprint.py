"""Compare Windows file lengths with filesystem allocations, including WOF."""
import argparse
from collections import defaultdict
import ctypes
import json
from pathlib import Path
import sys

from release_audit import safe_paths


class StandardInfo(ctypes.Structure):
    _fields_=[('allocated',ctypes.c_int64),('length',ctypes.c_int64),('links',ctypes.c_uint32),
              ('delete_pending',ctypes.c_ubyte),('directory',ctypes.c_ubyte)]


def usage(folder):
    import msvcrt
    query=ctypes.WinDLL('kernel32',use_last_error=True).GetFileInformationByHandleEx
    query.argtypes=[ctypes.c_void_p,ctypes.c_int,ctypes.c_void_p,ctypes.c_uint32]
    query.restype=ctypes.c_int
    groups=defaultdict(lambda:dict(files=0,logical=0,allocated=0,reduced=0))
    # Count the unnamed streams only. The release verifier forbids links and
    # compares all the file contents, even when NTFS has compressed a file.
    for path in safe_paths(folder):
        if not path.is_file():continue
        info=StandardInfo()
        with path.open('rb') as src:
            if not query(msvcrt.get_osfhandle(src.fileno()),1,ctypes.byref(info),ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
        if info.length!=path.stat().st_size or info.links!=1:
            raise ValueError('Unexpected size or hard-linked file during measurement')
        for name in ('total',path.relative_to(folder).parts[0]):
            row=groups[name]
            row['files']+=1
            row['logical']+=info.length
            row['allocated']+=info.allocated
            row['reduced']+=int(info.allocated<info.length)
    return dict(sorted(groups.items()))


if __name__=='__main__':
    if sys.platform!='win32':raise SystemExit('Requires Windows')
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--json',type=Path)
    opts=parser.parse_args()
    stats=usage(opts.folder.absolute())
    if opts.json:
        with opts.json.open('x',encoding='utf8') as out:
            json.dump(stats,out,indent=2,ensure_ascii=False)
    for key,v in stats.items():
        print(f"{key:18} {v['files']:6} files, {v['logical']/2**20:8.2f} MiB, "
              f"allocated {v['allocated']/2**20:8.2f} MiB, reduced {v['reduced']:5}")
