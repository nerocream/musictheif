"""Build-time reversible weight packing and Inno Setup file list."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import zlib

from restore_model import BLOCK,HEADER,LIMIT,MAGIC,LOW,MSB,SIGN,SHL,decode,pair

# Only immutable, pinned weights are eligible. Leave tiny and already
# compressed components to the normal installer compressor.
CANDIDATES=('duet','transkun','pianolite','homr')


def huffman(raw):
    c=zlib.compressobj(level=1,strategy=zlib.Z_HUFFMAN_ONLY)
    return c.compress(raw)+c.flush()


def transform(raw,width,prefix):
    count=(len(raw)-prefix)//width
    end=prefix+count*width
    m=raw[prefix+width-2:end:width]
    h=raw[prefix+width-1:end:width]
    exponent=pair(h,SHL,m,MSB)
    low=pair(m,LOW,h,SIGN)
    parts=[raw[:prefix],raw[end:]]
    parts.extend(raw[prefix+j:end:width] for j in range(width-2))
    parts.extend([low,min(huffman(exponent),zlib.compress(exponent,1),key=len)])
    return b''.join(parts)


def encode(raw):
    # The alignment of embedded raw tensors can vary within an ONNX file.
    # Pick a layout per block from a strided sample. No float is rounded.
    best=(0,0,raw)
    if len(raw)<512:return best
    sample=raw[:min(32768,len(raw))]
    sizes=[(len(transform(sample,w,p)),w,p) for w in (2,4) for p in range(w)]
    _,width,prefix=min(sizes)
    packed=transform(raw,width,prefix)
    if len(packed)<len(raw):best=(width,prefix,packed)
    # Sparse biases, headers and tables often prefer ordinary DEFLATE.
    if len(zlib.compress(sample,1)) < len(sample)*.90 or len(best[2])>len(raw)*.885:
        plain=zlib.compress(raw,5)
        if len(plain)<len(best[2]):best=(1,0,plain)
    return best


def make(source,target,expected):
    stats=Counter()
    size=source.stat().st_size
    if not 0<size<=LIMIT:raise ValueError('Unsupported model size')
    h=hashlib.sha256()
    with source.open('rb') as src,target.open('xb') as out:
        out.write(MAGIC)
        # Limit queued data. Building a large network must not keep a second
        # copy of the complete file in RAM.
        with ThreadPoolExecutor(max_workers=4) as pool:
            while True:
                group=[]
                for _ in range(8):
                    b=src.read(BLOCK)
                    if not b:break
                    group.append(b)
                if not group:break
                for raw,(mode,prefix,packed) in zip(group,pool.map(encode,group)):
                    if decode(packed,len(raw),mode,prefix)!=raw:
                        raise ValueError('Failed reversible block test')
                    h.update(raw)
                    out.write(HEADER.pack(mode,prefix,len(packed)))
                    out.write(packed)
                    stats[mode]+=1
    if h.hexdigest()!=expected:raise ValueError('Model changed during packing')
    return stats


def sources(folder):
    cfg=json.loads((folder/'config/components.json').read_text(encoding='utf8'))
    for name in CANDIDATES:
        item=cfg[name]
        for filename,expected in item['files'].items():
            relative=Path(item['directory'])/filename
            if relative.is_absolute() or '..' in relative.parts or relative.parts[0]!='models':
                raise ValueError('Unexpected model location')
            if (relative.suffix.lower() not in ('.pt','.pth','.safetensors','.onnx')
                    or (folder/relative).stat().st_size<8*1024*1024):continue
            yield relative,expected


COMPACT_EXTENSIONS=frozenset("""
.dll .pyd .exe .qm .py .dat .qml .qmltypes .ctb .cti .dic .mscx .xml .json
.yaml .pyx .txt .pt .pth .safetensors .onnx .task
""".split())


def compact_list(folder,working):
    # Only files in the freshly audited payload may be considered. In particular,
    # never enumerate the installation destination, which can contain user files.
    from release_audit import safe_paths
    entries=[]
    for path in safe_paths(folder):
        if path.suffix.lower() not in COMPACT_EXTENSIONS or not path.is_file():continue
        size=path.stat().st_size
        if size<16384:continue
        rel=path.relative_to(folder)
        name=str(rel)
        if (rel.is_absolute() or '..' in rel.parts or
                any(c in name for c in '*?":\n\r\t') or any(n.startswith('/') for n in rel.parts)):
            raise ValueError('Invalid application path in disk compression plan')
        entries.append((name,size))
    # A cumulative byte percentage is a better progress hint than file count.
    total=sum(n for _,n in entries)
    done=0
    rows=[]
    for name,size in sorted(entries):
        done+=size
        rows.append(f'{done*100//total}\t{name}')
    target=working/'compact-files.txt'
    target.write_text('\n'.join(rows)+'\n',encoding='utf-8-sig')
    return target


def prepare(folder,working):
    """Emit an exact list from pinned weights. Never scan a data directory."""
    import re
    files=[]
    for rel,digest in sources(folder):
        if not re.fullmatch(r'[A-Za-z0-9_/.-]+',rel.as_posix()) or not re.fullmatch(r'[a-f0-9]{64}',digest):
            raise ValueError('Unsafe model metadata')
        path=folder/rel
        dest=working/f'data{len(files)}.mwt'
        make(path,dest,digest)
        length=path.stat().st_size
        if dest.stat().st_size>=length:continue
        files.append((rel,dest,length,digest))
        print('Packed',rel.name[:18],length,'->',dest.stat().st_size,flush=True)
    return write_plan(files,working,folder)


def write_plan(files,working,folder):
    """Include plain payload first. The app runtime is ready before restore."""
    if not files:raise ValueError('Missing offline models')
    # Never let this script silently follow a path supplied by a file name.
    omitted=r'\tests\*,\input\*,\output\*,\preferences\*,\logs\*,__pycache__\*,*.pyc,*.log,*.env,library.path'
    omitted+=','.join(['']+['\\'+str(rel) for rel,_,_,_ in files])
    restore=Path(__file__).with_name('restore_model.py')
    plan=compact_list(folder,working)
    entries=[f'Source: "{restore}"; Flags: dontcopy noencryption',
             f'Source: "{plan}"; Flags: dontcopy noencryption',
             'Source: "{#Out}\\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs sortfilesbyextension sortfilesbyname; '
             f'Excludes: "{omitted}"']
    # Restore one file at a time. Use an Inno external entry with a pinned hash
    # so the native file installer, including rollback, owns the actual model.
    for rel,dest,length,digest in sorted(files,key=lambda item:-item[2]):
        entries.append(f'Source: "{dest}"; DestDir: "{{tmp}}"; '
                       f"Flags: ignoreversion nocompression deleteafterinstall; "
                       f"AfterInstall: RestoreModel('{dest.name}', '{digest}', {length})")
        entries.append(f'Source: "{{tmp}}\\{dest.name}"; DestDir: "{{app}}\\{rel.parent}"; DestName: "{rel.name}"; '
                       f'Flags: external ignoreversion; ExternalSize: {length}; Hash: "{digest}"; '
                       f"AfterInstall: ClearModel('{dest.name}')")
    include=working/'models.iss'
    include.write_text('\n'.join(entries)+'\n',encoding='utf-8-sig')
    return ['/DPackList='+str(include)]
