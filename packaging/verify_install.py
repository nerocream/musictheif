"""Check an isolated test install against the staged release, without using any API."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import stage
from check_icons import check_icons
from release_audit import EXE,ROOT,safe_paths,sha256


def files(folder):
    return {p.relative_to(folder):p.stat().st_size for p in safe_paths(folder) if p.is_file()}


def verify_install(target,source=None):
    target=Path(target).absolute()
    source=Path(source or stage.OUT).absolute()
    scratch=(ROOT/'.build').resolve()
    if (not target.resolve().is_relative_to(scratch) or target.resolve()==scratch or
            not (target/EXE).is_file() or target.resolve()==source.resolve()):
        raise ValueError('请选择项目内的隔离试装目录')
    stage.verify(source)
    original=files(source)
    new=files(target)
    if original!=new:
        print('Missing',len(set(original)-set(new)),'Extra',len(set(new)-set(original)),
              'Size mismatch',sum(original[p]!=new[p] for p in original.keys()&new.keys()))
        raise ValueError('安装文件清单不匹配。')
    print('File count',len(new),'bytes',sum(new.values()),flush=True)
    check_icons(ROOT/'packaging/icon.ico',target/EXE,source/EXE)
    for binary in (source/EXE,target/EXE):
        raw=binary.read_bytes()
        if 'library.path'.encode('utf-16le') in raw or stage.PRODUCT.encode('utf-16le') not in raw:
            raise ValueError('需要独立版的启动程序。')
    for p in new:
        if p.as_posix()=='config/installed.txt':continue
        if p.as_posix()=='config/components.json':
            if (source/p).read_bytes()!=stage.release_components():
                raise ValueError('发行组件与批准的版本不一致。')
            continue
        if p.parts[0] in ('app','config','models','packaging') and sha256(ROOT/p)!=sha256(source/p):
            raise ValueError('工作区代码或资源已变更，请重新暂存。')
    print('App source, models and staged installer payload agree',flush=True)
    def compare(p):
        if sha256(target/p)!=sha256(source/p):
            raise ValueError('安装文件与审查过的文件不同。')
    with ThreadPoolExecutor(max_workers=4) as pool:
        for _ in pool.map(compare,new):pass
    print('Every installed file matches the staged SHA-256',flush=True)
    return len(new)


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('target',type=Path)
    p.add_argument('--source',type=Path,default=stage.OUT)
    args=p.parse_args()
    verify_install(args.target,args.source)
