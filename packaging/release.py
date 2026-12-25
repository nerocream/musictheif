"""Create and seal a local Windows installer. This program never uploads anything."""
import argparse
import json
from pathlib import Path
import shutil
import tempfile

import build
import stage
from check_icons import check_icons
from release_audit import (Audit,DISTRIBUTABLE,EXE,LOCK,ROOT,ROOT_NAMES,SETUP,
                           is_link,safe_paths,sha256,ast_values)
from stage import PRODUCT,VERSION,APP_ID
from verify_install import verify_install

PACK=ROOT/'packaging'
BASENAME=Path(SETUP).stem
WORK=ROOT/'.build'/('public-'+VERSION)
PUBLIC=ROOT/'发布版'/BASENAME
NOTES='发布说明.txt'
HASHES='SHA256.txt'
INPUTS=('app.manifest','icon.ico','launcher.cs','shipu.iss','build.py','stage.py',
        'release.py','release_audit.py','release-notes.txt','check_icons.py','verify_install.py',
        'model_pack.py','restore_model.py','ffmpeg/build.sh','ffmpeg/component.json','ffmpeg/SOURCE.txt')


def fingerprint(groups):
    return {'product':PRODUCT,'version':VERSION,'id':APP_ID,'arch':'windows-x64',
            'inputs':{name:sha256(PACK/name) for name in INPUTS},
            'groups':groups}


def compare_lock(actual,lock=LOCK):
    approved=json.loads(lock.read_text(encoding='utf8'))
    if actual!=approved:
        changed=[k for k in sorted(set(actual.get('groups',{}))|set(approved.get('groups',{})))
                 if actual.get('groups',{}).get(k)!=approved.get('groups',{}).get(k)]
        raise ValueError('Unreviewed product, build inputs or files. Changed group count: '+str(len(changed)))


def inspect_payload(base):
    base=Path(base).absolute()
    if not __debug__:raise RuntimeError('Release validation requires assertions')
    if is_link(base) or {d.name for d in base.iterdir()}!=ROOT_NAMES:
        raise ValueError('Unexpected staged root')
    audit=Audit().inspect(base)
    # The temporary decoder is installer-only and is not part of the installed
    # tree. Check its source and string literals with the same rules as the app.
    helper=Path('packaging/restore_model.py')
    raw=(ROOT/helper).read_bytes()
    audit.text(helper,raw)
    audit.text(helper,ast_values(raw))
    audit.finish()
    stage.verify(base)
    check_icons(PACK/'icon.ico',base/EXE)
    binary=(base/EXE).read_bytes()
    if (not binary.startswith(b'MZ') or PRODUCT.encode('utf-16le') not in binary or
            any(s.encode('utf-16le') in binary for s in ['library.path','.venv',r'tools\python'])):
        raise ValueError('Not an independent desktop launcher')
    return fingerprint(audit.inventory())


def verify_payload(base):
    facts=inspect_payload(base)
    compare_lock(facts)
    print('All staged groups and build inputs match the reviewed lock')
    return facts


def notes():
    s=(PACK/'release-notes.txt').read_text(encoding='utf8').format(product=PRODUCT,version=VERSION)
    return s.replace('\n','\r\n').encode('utf-8-sig')


def checksums(directory):
    return ''.join(f'{sha256(directory/p)}  {p}\r\n' for p in (SETUP,NOTES)).encode('utf8')


def verify_public(directory,expected_installer):
    if is_link(directory) or {p.name for p in directory.iterdir()}!=DISTRIBUTABLE:
        raise ValueError('Supply only the three approved distribution files')
    for path in safe_paths(directory):
        if not path.is_file() or path.parent!=directory or not path.stat().st_size:
            raise ValueError('Incomplete distribution')
    if ((directory/NOTES).read_bytes()!=notes() or
            (directory/HASHES).read_bytes()!=checksums(directory) or
            sha256(directory/SETUP)!=expected_installer):
        raise ValueError('Release notes, setup or checksum changed')
    check_icons(PACK/'icon.ico',directory/SETUP)
    Audit().inspect(directory,distribution=True).finish()
    print('Checked distribution content, setup icon and SHA-256')


def paths(work):
    scratch=(ROOT/'.build').resolve()
    work=Path(work).absolute()
    if work.parent!=ROOT/'.build' or work.resolve().parent!=scratch or not work.name.startswith('public-'):
        raise ValueError('Select a dedicated .build/public-* workspace')
    work.mkdir(exist_ok=True)
    if is_link(work):raise ValueError('Invalid staging folder')
    for child in work.iterdir():
        if is_link(child):raise ValueError('Unexpected link in packaging area')
    return work/'payload',work/'candidate',work/'proof.json'


def inventory(work):
    """Write a review candidate. Approval of the lock is deliberately separate."""
    paths(work)
    facts=inspect_payload(stage.OUT)
    target=work/'review.json'
    target.write_text(json.dumps(facts,ensure_ascii=False,indent=2)+'\n',encoding='utf-8',newline='\n')
    print('Review group counts and fingerprints before updating packaging/public.lock.json')


def compile_setup(work):
    payload,candidate,proof=paths(work)
    if any(p.exists() for p in (payload,candidate,proof)):
        raise FileExistsError('Choose a fresh public-* workspace, the existing build was left untouched.')
    approved=json.loads(LOCK.read_text(encoding='utf8'))
    compare_lock(fingerprint(approved['groups']))
    previous=stage.OUT
    try:
        stage.OUT=payload
        stage.build_runtime()
        build.build_exe(update_workspace=False)
        stage.build_ui()
        verify_payload(payload)
        launcher=sha256(payload/EXE)
        build.installer(candidate)
    finally:
        stage.OUT=previous
    if sha256(payload/EXE)!=launcher:
        raise ValueError('Staged launcher changed during build')
    (candidate/NOTES).write_bytes(notes())
    (candidate/HASHES).write_bytes(checksums(candidate))
    digest=sha256(candidate/SETUP)
    verify_public(candidate,digest)
    proof.write_text(json.dumps(dict(setup=digest,launcher=launcher,lock=sha256(LOCK))),encoding='utf8')
    print('Candidate verified. Run the isolated installation before finalize.')


def finalize(work,trial):
    payload,candidate,proof=paths(work)
    if PUBLIC.exists():raise FileExistsError('The destination already exists. Existing releases are never replaced.')
    record=json.loads(proof.read_text(encoding='utf8'))
    if record['launcher']!=sha256(payload/EXE) or record['lock']!=sha256(LOCK):
        raise ValueError('Build inputs changed after compilation')
    verify_payload(payload)
    verify_public(candidate,record['setup'])
    verify_install(trial,payload)
    PUBLIC.parent.mkdir(exist_ok=True)
    if is_link(PUBLIC.parent) or PUBLIC.parent.resolve().parent!=ROOT:
        raise ValueError('Invalid public destination')
    # Copy only unnamed file data, never ACL metadata or alternate streams.
    with tempfile.TemporaryDirectory(dir=work,prefix='sealed-') as base:
        folder=Path(base)/BASENAME
        folder.mkdir()
        for name in sorted(DISTRIBUTABLE):
            with (candidate/name).open('rb') as src,(folder/name).open('xb') as dest:
                shutil.copyfileobj(src,dest,4*1024**2)
        verify_public(folder,record['setup'])
        if PUBLIC.exists():raise FileExistsError('Destination exists')
        folder.rename(PUBLIC)
    print('Local release complete',BASENAME,record['setup'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('inventory','build','finalize','check'))
    parser.add_argument('--work',type=Path,default=WORK)
    parser.add_argument('--trial',type=Path)
    args=parser.parse_args()
    work=args.work.absolute()
    if args.action=='inventory':inventory(work)
    elif args.action=='build':compile_setup(work)
    elif args.action=='finalize':
        if not args.trial:parser.error('A verified isolated installation is required')
        finalize(work,args.trial)
    elif args.action=='check':
        _,_,proof=paths(work)
        verify_public(PUBLIC,json.loads(proof.read_text(encoding='utf8'))['setup'])


if __name__=='__main__':main()
