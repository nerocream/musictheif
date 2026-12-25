"""Lossless layout for dense model data in the installer only.

Each block is raw, DEFLATE or byte planes plus a DEFLATE exponent plane.
The decoder is deliberately self-contained. It runs once with the bundled
interpreter in isolated mode, before the application may be started. It
does not import the app, load tensor objects, or interpret model metadata.
"""
import hashlib
import os
from pathlib import Path
import struct
import sys
import tempfile
import zlib

MAGIC=b'MWT\x01'
BLOCK=1024*1024
HEADER=struct.Struct('<BBI')
LIMIT=1024*1024*1024
# For a byte plane, a lookup table followed by big-int OR works on all
# bytes in one batch. The operations below are exact bit rearrangements.
SIGN=bytes(i&128 for i in range(256))
LOW=bytes(i&127 for i in range(256))
SHL=bytes((i<<1)&255 for i in range(256))
MSB=bytes(i>>7 for i in range(256))
SHR=bytes(i>>1 for i in range(256))
LSB=bytes((i&1)<<7 for i in range(256))


def pair(x,xt,y,yt):
    if len(x)!=len(y):raise ValueError('Mismatched plane length')
    return (int.from_bytes(x.translate(xt),'little') |
            int.from_bytes(y.translate(yt),'little')).to_bytes(len(x),'little')


def inflate(src,size):
    stream=zlib.decompressobj()
    data=stream.decompress(src,size+1)
    if len(data)!=size or not stream.eof or stream.unused_data or stream.unconsumed_tail:
        raise ValueError('Bad compressed length')
    return data


def decode(data,size,mode,prefix):
    if mode==0 and not prefix and len(data)==size:return data
    if mode==1 and not prefix:return inflate(data,size)
    if mode not in (2,4) or prefix>=mode or size<prefix+mode:
        raise ValueError('Invalid weight block')
    width=mode
    count=(size-prefix)//width
    tail=size-count*width
    end=tail+count*(width-1)
    if len(data)<=end:raise ValueError('Missing weight plane')
    m=data[end-count:end]
    e=inflate(data[end:],count)
    y=bytearray(size)
    y[:prefix]=data[:prefix]
    pos=prefix+count*width
    y[pos:]=data[prefix:tail]
    for j in range(width-2):
        start=tail+j*count
        y[prefix+j:pos:width]=data[start:start+count]
    y[prefix+width-2:pos:width]=pair(m,LOW,e,LSB)
    y[prefix+width-1:pos:width]=pair(e,SHR,m,SIGN)
    return y


def restore(path,length,digest):
    """Never replace a file unless the exact original length and hash match."""
    if not 0<length<=LIMIT or len(digest)!=64:raise ValueError('Invalid model descriptor')
    path=Path(path)
    if path.is_symlink() or not path.is_file():raise ValueError('Invalid weight file')
    tmp=None
    try:
        with path.open('rb') as src:
            if src.read(len(MAGIC))!=MAGIC:raise ValueError('Bad weight header')
            h=hashlib.sha256()
            with tempfile.NamedTemporaryFile(dir=path.parent,prefix='model-',suffix='.tmp',delete=False) as out:
                tmp=Path(out.name)
                left=length
                while left:
                    header=src.read(HEADER.size)
                    if len(header)!=HEADER.size:raise ValueError('Missing weight header')
                    mode,prefix,n=HEADER.unpack(header)
                    size=min(BLOCK,left)
                    if not 0<n<=size:raise ValueError('Invalid block length')
                    raw=src.read(n)
                    if len(raw)!=n:raise ValueError('Truncated model block')
                    value=decode(raw,size,mode,prefix)
                    out.write(value)
                    h.update(value)
                    left-=size
                if src.read(1) or h.hexdigest()!=digest:
                    raise ValueError('Model fingerprint mismatch')
                out.flush()
                os.fsync(out.fileno())
        os.replace(tmp,path)
        tmp=None
    finally:
        if tmp is not None:tmp.unlink(missing_ok=True)


if __name__=='__main__':
    if len(sys.argv)!=4:raise SystemExit(2)
    try:restore(Path(sys.argv[1]),int(sys.argv[2]),sys.argv[3])
    except Exception:raise SystemExit(3)
