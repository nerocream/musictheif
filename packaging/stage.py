"""Offline Windows distribution. See release.py for the clean public build."""
from pathlib import Path
import json
import shutil
import re
import sys
import hashlib

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from product import PRODUCT,VERSION,APP_ID
OUT=ROOT/'dist'/PRODUCT
PY=ROOT/'tools/python/cpython-3.11.18-windows-x86_64-none'
SITE=ROOT/'.venv/Lib/site-packages'
CPU=ROOT/'.build/torch-cpu'

MEDIA=ROOT/'packaging/ffmpeg'
MEDIA_NOTICES=('FFmpeg-COPYING.LGPLv3.txt','FFmpeg-LICENSE.md','libaom-LICENSE.txt',
               'libaom-PATENTS.txt','zlib-LICENSE.txt','bzip2-LICENSE.txt','xz-COPYING.txt',
               'xz-COPYING.0BSD.txt','winpthreads-COPYING.txt')


def release_components():
    """The lab encoder stays in tools. Only the release decoder's pin changes."""
    manifest=json.loads((ROOT/'config/components.json').read_text(encoding='utf8'))
    media=json.loads((MEDIA/'component.json').read_text(encoding='utf8'))
    if (set(media)!={'version','path','source','sha256'} or media['path']!='tools/ffmpeg.exe'
            or media['version']!=manifest['ffmpeg']['version']
            or not re.fullmatch(r'[0-9a-f]{64}',media['sha256'])):
        raise ValueError('Unexpected release FFmpeg metadata')
    manifest['ffmpeg']=media
    return (json.dumps(manifest,ensure_ascii=False,indent=2)+'\n').encode('utf8')


def stage_media():
    copy(MEDIA/'ffmpeg.exe',OUT/'tools/ffmpeg.exe')
    for filename in MEDIA_NOTICES:
        copy(ROOT/'packaging/licenses/ffmpeg'/filename,OUT/'licenses/ffmpeg'/filename)
    for filename in ('build.sh','SOURCE.txt'):
        copy(MEDIA/filename,OUT/'licenses/ffmpeg'/filename)
    (OUT/'config').mkdir(parents=True,exist_ok=True)
    (OUT/'config/components.json').write_bytes(release_components())


def included(rel):
    """Omit development tools and unused codecs, without changing model precision."""
    parts=rel.parts
    if parts[:1]==('tests',):return False
    if parts[:3]==('runtime','Lib','site-packages'):
        module=parts[3:]
        if not module:return True
        name=module[0]
        if name in ('examples','tests','bin','soxr.libs','pylab.py','_distutils_hack','pypdfium2_cli'):return False
        if rel.suffix.lower() in {'.whl','.pth','.pdb','.pyc','.pyo'}:return False
        if any(x in {'tests','test','benchmarks','examples'} for x in module[1:-1]):return False
        # Installation receipts may reference the developer's package cache,
        # source checkout, timestamps, build arguments or neighbouring files.
        if name.endswith('.dist-info') and rel.name in {
                'uv_cache.json','uv_build.json','direct_url.json','REQUESTED',
                'INSTALLER','DELVEWHEEL','RECORD'}:return False
        if name=='cv2' and rel.name.startswith('opencv_videoio_ffmpeg'):return False
        if name=='PIL' and rel.name.startswith('_avif.'):return False
        if module[:2]==('torch','bin'):return False
        if name=='torio' and rel.suffix.lower()=='.pyd':return False
        if name=='onnxruntime' and (rel.name=='onnxruntime.dll' or
                module[1:2] in [('transformers',),('quantization',)]):return False
        if module==('pretty_midi','TimGM6mb.sf2'):return False
    if parts[:3]==('tools','mscore-dist','MuseScore 4'):
        if parts[3:4] in (('lib',),('include',),('autobotscripts',)) or parts[3:5]==('bin','qmltooling'):return False
        if parts[3:4] in [('locale',),('translations',)] and rel.suffix=='.qm':
            return bool(re.search(r'_(zh|en)(_|$)',rel.stem))
    return True


def ship_module(rel,cpu):
    top=rel.parts[0]
    name=top.split('-')[0].lower()
    if top in ('torch','torchaudio','torio','torchgen','functorch') or name in ('torch','torchaudio'):
        if not cpu:return False
    if any(x in ('test','tests','testing','benchmarks') for x in rel.parts[1:-1]) and top in (
           'numpy','scipy','pandas','sympy','networkx','matplotlib','onnxruntime'):
        if 'testing' not in rel.parts[1:-1] and '_testing' not in rel.parts[1:-1]:return False
    if name in {'absl','seaborn','matplotlib','mpl_toolkits','fonttools','tensorboard',
                'tensorboard_data_server','werkzeug','markdown','grpc','grpcio','contourpy','kiwisolver',
                'pytorch_ranger','torch_optimizer','imageio_ffmpeg','hf_xet','setuptools','wheel',
                'sox','soxr','pydub','cycler','ncls'}:return False
    if rel.name=='.lock':return False
    if top=='PySide6' and len(rel.parts)>1:
        if len(rel.parts)==2:
            return rel.suffix=='.py' or rel.name.lower() in {
                'qtcore.pyd','qtgui.pyd','qtwidgets.pyd','qtsvg.pyd','qtnetwork.pyd',
                'qt6core.dll','qt6gui.dll','qt6widgets.dll','qt6svg.dll','qt6network.dll',
                'qt6printsupport.dll','pyside6.abi3.dll','qt.conf','msvcp140.dll','msvcp140_1.dll',
                'msvcp140_2.dll','vcruntime140.dll','vcruntime140_1.dll'}
        return rel.parts[1]=='plugins' and rel.name.lower() in {
            'qwindows.dll','qoffscreen.dll','qjpeg.dll','qsvg.dll','qsvgicon.dll','qico.dll',
            'qmodernwindowsstyle.dll','qwindowsvistastyle.dll'}
    if top=='cv2' and rel.suffix=='.xml' and rel.name!='haarcascade_frontalface_default.xml':
        return False
    return True


def copy(source,target):
    if target.is_relative_to(OUT) and not included(target.relative_to(OUT)):
        return
    if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
        raise ValueError('Build input outside the project or linked file')
    target.parent.mkdir(exist_ok=True,parents=True)
    if target.exists():
        a,b=source.stat(),target.stat()
        if (a.st_size,a.st_mtime_ns)==(b.st_size,b.st_mtime_ns):
            return
    shutil.copy2(source,target)


def tree(source,target,*,python=False,system=False,modules=False):
    for p in source.rglob('*'):
        if not p.is_file(): continue
        rel=p.relative_to(source)
        if target==OUT/'app' and p.suffix.lower() not in ('.py','.svg'):continue
        if '__pycache__' in rel.parts or p.suffix.lower() in ('.pyc','.pyo','.pdb','.lib'):
            continue
        if modules and not ship_module(rel,source==CPU):
            continue
        if system and rel.parts[0] in ('Lib','DLLs','tcl','libs','Scripts','include','BUILD'):
            continue
        if python:
            if p.suffix.lower() in ('.h','.hpp','.cpp','.cuh','.a','.obj','.c','.pxd','.pyi'):continue
            if rel.parts[0] in ('test','site-packages','include','idlelib','ensurepip','pip','pip-26.3.1.dist-info','pydoc_data'):
                continue
            if rel.parts[0]=='torch' and len(rel.parts)>1 and rel.parts[1] in ('include','share','test'):continue
            if rel.parts[:2]==('transkun','pretrained'): continue
            if rel.parts[0] in ('imageio_ffmpeg',) and rel.parts[1:2]==('binaries',):continue
            if p.name=='direct_url.json': continue
        copy(p,target/rel)


def build_runtime(no_cpu=False):
    OUT.mkdir(parents=True,exist_ok=True)
    runtime=OUT/'runtime'
    print('CPython')
    tree(PY,runtime,system=True)
    tree(PY/'Lib',runtime/'Lib',python=True)
    for sub in ('DLLs',):
        tree(PY/sub,runtime/sub)
    print('Windows GUI and inference runtime')
    tree(SITE,runtime/'Lib/site-packages',python=True,modules=True)
    if not no_cpu:build_cpu()
    print('Pretrained weights')
    build_models()
    print('Local tools')
    path='tools/mscore-dist/MuseScore 4'
    tree(ROOT/path,OUT/path)
    for path in ('tools/yt-dlp.exe','tools/deno.exe'):
        copy(ROOT/path,OUT/path)
    for path in ('tools/DuET/LICENSE','tools/DuET/LICENSE-MODEL','tools/DuET/THIRD_PARTY_NOTICES.md'):
        copy(ROOT/path,OUT/'licenses'/'DuET'/Path(path).name)
    print('Offline runtime complete')

def build_models():
    cfg=json.loads((ROOT/'config/components.json').read_text(encoding='utf8'))
    for name in ('transkun','duet','pianolite','keynet','comparison','mediapipe','homr','pianolite_code'):
        component=cfg[name]
        for filename in component['files']:
            rel=Path(component['directory'])/filename
            if rel.is_absolute() or '..' in rel.parts:raise ValueError('Unexpected model path')
            copy(ROOT/rel,OUT/rel)
    for folder,extras in {
        'models/DuET':['README.md','LICENSE-MODEL'],
        'models/Homr':['Changelog.md','LICENSE','LICENSE_EXCEPTION.md','LICENSE_FAQ.md','LICENSE_WEIGHTS.md','README.md'],
        'models/PianoLite':['README.md'],
        'models/Transkun_NoExt':['LICENSE','README.upstream.md'],
        'tools/PianoVid-R':['LICENSE','README.md'],
    }.items():
        for filename in extras:copy(ROOT/folder/filename,OUT/folder/filename)

def build_cpu():
    if not (CPU/'torch/lib/torch_cpu.dll').is_file() or (CPU/'torch/lib/torch_cuda.dll').exists():
        raise ValueError('请先准备匹配的 CPU 版 PyTorch 与 torchaudio。')
    tree(CPU,OUT/'runtime/Lib/site-packages',python=True,modules=True)
    print('CPU runtime ready')


def build_ui():
    tree(ROOT/'app',OUT/'app')
    # The three piano libraries are needed by incremental desktop builds too.
    piano=json.loads((ROOT/'config/components.json').read_text(encoding='utf8'))['piano']
    for filename in piano['files']:
        rel=Path(piano['directory'])/filename
        copy(ROOT/rel,OUT/rel)
    for notice in ('FluidSynth-LICENSE.txt','libsndfile-COPYING.txt','SDL3-LICENSE.txt'):
        copy(ROOT/'packaging/licenses/piano'/notice,OUT/'licenses/piano'/notice)
    for name,alias in [('COPYING','GPL-3.0.txt'),('COPYING.LESSER','LGPL-3.0.txt')]:
        copy(SITE/'verovio-6.5.0.dist-info/licenses'/name,OUT/'licenses'/alias)
    copy(ROOT/'packaging/licenses/Deno-MIT.txt',OUT/'licenses/Deno-MIT.txt')
    copy(ROOT/'tools/mscore-dist/MuseScore 4/sound/MS Basic_License.md',
         OUT/'tools/mscore-dist/MuseScore 4/sound/MS Basic_License.md')
    build_models()
    # Also include the live engraver in incremental builds over a 1.2 runtime.
    for name in ('verovio','verovio.libs','verovio-6.5.0.dist-info'):
        if not (SITE/name).is_dir():
            raise ValueError('请先安装 config/ui.txt 中声明的 Verovio 及其运行库。')
        tree(SITE/name,OUT/'runtime/Lib/site-packages'/name,python=True)
    stage_media()
    for path in ('config/ui.txt','packaging/NOTICE.txt'):
        if (ROOT/path).is_file():
            copy(ROOT/path,OUT/path)
    from importlib.metadata import distributions
    versions=sorted({d.metadata['Name']+'=='+d.version for d in distributions(
                    path=[str(OUT/'runtime/Lib/site-packages')]) if d.metadata['Name']})
    (OUT/'config/installed.txt').write_text('\n'.join(versions)+'\n',encoding='utf8')
    if (ROOT/'packaging/icon.ico').exists():
        copy(ROOT/'packaging/icon.ico',OUT/'icon.ico')
    print('Application files staged')


def verify(base=None):
    if not __debug__:raise RuntimeError('Refusing to skip build checks in optimized mode')
    base=Path(base or OUT)
    assert (base/(PRODUCT+'.exe')).is_file()
    assert (base/'icon.ico').read_bytes()==(ROOT/'packaging/icon.ico').read_bytes()
    for notice in ('GPL-3.0.txt','LGPL-3.0.txt','Deno-MIT.txt'):
        assert (base/'licenses'/notice).is_file(),notice
    site=base/'runtime/Lib/site-packages'
    for source in (ROOT/'app').rglob('*.py'):
        relative=source.relative_to(ROOT)
        assert (base/relative).read_bytes()==(ROOT/relative).read_bytes(),relative
    assert list((site/'verovio').glob('*.pyd')) and list((site/'verovio.libs').glob('*.dll'))
    assert (site/'verovio/data/fonts/Bravura.woff2').is_file()
    assert (site/'verovio-6.5.0.dist-info/licenses/COPYING.LESSER').is_file()
    manifest=(base/'config/components.json').read_bytes()
    if manifest!=release_components():raise ValueError('Wrong release component manifest')
    for name in (*MEDIA_NOTICES,'build.sh','SOURCE.txt'):
        assert (base/'licenses/ffmpeg'/name).is_file(),name
    cfg=json.loads(manifest)
    for m in cfg.values():
        items=m.get('files',{}) if 'directory' in m else {m['path']:m['sha256']}
        for path,digest in items.items():
            f=base/m.get('directory','')/path
            with f.open('rb') as fp:
                assert hashlib.file_digest(fp,'sha256').hexdigest()==digest, f
    for loc in (site,base/'tools/mscore-dist/MuseScore 4'):
        extra=next((p for p in loc.rglob('*') if p.is_file() and not included(p.relative_to(base))),None)
        if extra is not None:raise ValueError('请先在干净目录构建精简版 '+str(extra))
    for name in ('output','input','preferences','logs','.venv','tests','run.json','library.path'):
        assert not (base/name).exists(),name
    allowed={'app','tools','runtime','config','models','licenses','packaging',PRODUCT+'.exe','icon.ico'}
    for path in base.iterdir():
        if path.name not in allowed:raise RuntimeError('Unexpected release file: '+path.name)
    for sub in ('app','config','models','licenses','packaging','tools/PianoVid-R'):
        for path in (base/sub).rglob('*'):
            if not path.is_file():continue
            rel=path.relative_to(base)
            if path.name in ('desktop.json','origin.json','responses.json','fingering.json','run.json') or (
                    path.suffix.lower() in ('.mp4','.mkv','.webm','.log','.env','.key','.wav')):
                raise RuntimeError('Private or temporary file in release: '+str(rel))
            if sub=='app' and path.suffix.lower() in ('.mid','.midi','.mscz','.musicxml'):
                raise RuntimeError('Unexpected score in application: '+str(rel))
            if sub=='app' and not (ROOT/rel).is_file():
                raise RuntimeError('Unexpected application module: '+str(rel))
    print('Verified independent runtime binaries and model fingerprints')


if __name__=='__main__':
    if '--runtime' in sys.argv: build_runtime('--base-only' in sys.argv)
    if '--cpu' in sys.argv:build_cpu()
    build_ui()
    if '--verify' in sys.argv: verify()
