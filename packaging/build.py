"""Local workspace build. Use release.py to produce the audited public setup."""
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile
import stage
from stage import ROOT,PRODUCT,APP_ID,VERSION


def launcher(binary,*,workspace=False):
    """The public launcher is compiled without any local workspace fallback."""
    if not re.fullmatch(r'\d+\.\d+\.\d+',VERSION):
        raise ValueError('Bad version')
    if not re.fullmatch(r'[A-Za-z0-9]+',APP_ID) or not re.fullmatch(r'[\w -]+',PRODUCT):
        raise ValueError('Bad product name')
    csc=Path(os.environ['SystemRoot'])/'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    binary.parent.mkdir(exist_ok=True,parents=True)
    with tempfile.TemporaryDirectory(dir=ROOT/'.build') as scratch:
        info=Path(scratch)/'Identity.cs'
        info.write_text(f'''using System.Reflection;
[assembly: AssemblyTitle("{PRODUCT}")]
[assembly: AssemblyProduct("{PRODUCT}")]
[assembly: AssemblyDescription("{PRODUCT} · 钢琴转谱、编辑与复核")]
[assembly: AssemblyVersion("{VERSION}.0")]
[assembly: AssemblyFileVersion("{VERSION}.0")]
internal static class Identity {{
    internal const string Name="{PRODUCT}";
    internal const string Id="{APP_ID}";
}}
''',encoding='utf-8-sig')
        tmp=Path(scratch)/binary.name
        subprocess.run([csc,'/nologo','/optimize+','/platform:x64','/target:winexe','/codepage:65001',
                        '/define:'+('WORKSPACE' if workspace else 'STANDALONE'),
                        '/win32icon:'+str(ROOT/'packaging/icon.ico'),
                        '/win32manifest:'+str(ROOT/'packaging/app.manifest'),'/out:'+str(tmp),
                        '/reference:System.Windows.Forms.dll',info,ROOT/'packaging/launcher.cs'],
                       cwd=ROOT,check=True)
        os.replace(tmp,binary)


def build_exe(*,update_workspace=True):
    launcher(stage.OUT/(PRODUCT+'.exe'))
    if update_workspace:launcher(ROOT/(PRODUCT+'.exe'),workspace=True)


def installer(destination,*,linked=False):
    destination.mkdir(exist_ok=True,parents=True)
    if destination.resolve().is_relative_to(stage.OUT.resolve()):
        raise ValueError('Installer output cannot be inside the application')
    switches=['/DVersion='+VERSION,'/DAppName='+PRODUCT,'/DAppFolder='+APP_ID,
              '/DOut='+str(stage.OUT),'/O'+str(destination)]
    if linked:
        switches.extend(['/DLinkedOnly','/DLauncher='+str(ROOT/(PRODUCT+'.exe'))])
    with tempfile.TemporaryDirectory(prefix='pack-',dir=ROOT/'.build') as td:
        if not linked:
            from model_pack import prepare
            switches.extend(prepare(stage.OUT,Path(td)))
        subprocess.run([ROOT/'.build/inno/ISCC.exe','/Q',*switches,ROOT/'packaging/shipu.iss'],cwd=ROOT,check=True)


if __name__=='__main__':
    if not set(sys.argv[1:])<=set(('--runtime','--installer','--linked','--skip-workspace-exe')):
        raise SystemExit('Use packaging/release.py for audited public releases')
    if '--runtime' in sys.argv:stage.build_runtime()
    build_exe(update_workspace='--skip-workspace-exe' not in sys.argv)
    stage.build_ui()
    stage.verify()
    if '--linked' in sys.argv:installer(ROOT/'安装包',linked=True)
    if '--installer' in sys.argv:
        from release import verify_payload
        verify_payload(stage.OUT)
        installer(ROOT/'安装包')
