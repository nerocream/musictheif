"""Install a self-contained Windows application from an extracted source archive."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SOURCE = Path(__file__).resolve().parents[1]
VERSION = '1.9.1'
HOME = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'Programs' / 'MusicTheif'
ROOT = HOME / VERSION
UV = HOME / 'bootstrap' / 'uv.exe'
PY = ROOT / '.venv/Scripts/python.exe'
READY = ROOT / '.installed.json'
PINS = (
    'requirements.txt', 'config/components.json', 'config/ui.txt', 'config/downloads.json',
    'scripts/cpu.txt', 'scripts/zip_duet.py', 'scripts/components.py',
)
EXTRA = (
    'LICENSE', 'THIRD_PARTY.md', 'packaging/icon.ico', 'packaging/NOTICE.txt',
    'packaging/public.lock.json', 'scripts/start_windows.py',
    'models/DuET/LICENSE-MODEL', 'models/PianoLite/README.md', 'tools/PianoVid-R/LICENSE',
)


def digest(file: Path) -> str:
    with file.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def sources(source: Path):
    """Exclude all projects, local configuration, credentials and build caches."""
    lock = json.loads((source / 'packaging/public.lock.json').read_bytes())
    files = sorted(p for p in (source / 'app').rglob('*')
                   if p.is_file() and p.suffix in ('.py', '.svg'))
    rows = [(p.relative_to(source).as_posix(), p.stat().st_size, digest(p)) for p in files]
    key = hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode())
    if (key.hexdigest() != lock['groups']['app']['sha256'] or lock['version'] != VERSION or
            digest(source / 'packaging/icon.ico') != lock['inputs']['icon.ico']):
        raise ValueError('程序文件与版本清单不一致。请重新解压完整 ZIP。')
    names = [row[0] for row in rows] + list(PINS + EXTRA)
    for name in names:
        path = source / name
        if not path.is_file() or not path.resolve().is_relative_to(source):
            raise ValueError(f'缺少有效文件 {name}。请先完整解压。')
    return names


def copy_source(source: Path, root: Path):
    """Stage all program files before replacing any of the installed version."""
    names = sources(source)
    root.mkdir(exist_ok=True, parents=True)
    root = root.resolve()
    stage = Path(tempfile.mkdtemp(prefix='.update-', dir=root))
    prepared, installed = [], []
    keep_backup = False
    try:
        for name in names:
            src, dst = source / name, root / name
            if not dst.resolve().is_relative_to(root) or dst.is_symlink():
                raise ValueError('安装目录中发现意外链接。')
            if dst.is_file() and digest(src) == digest(dst):
                continue
            new = stage / 'new' / name
            new.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(src, new)
            if digest(new) != digest(src):
                raise OSError('未能完整写入安装文件，请检查磁盘空间后重试。')
            old = None
            if dst.exists():
                old = stage / 'old' / name
                old.parent.mkdir(exist_ok=True, parents=True)
                shutil.copy2(dst, old)
            dst.parent.mkdir(exist_ok=True, parents=True)
            prepared.append((new, dst, old))

        # A busy file must not leave an updated worker with an older pipeline.
        try:
            for new, dst, old in prepared:
                os.replace(new, dst)
                installed.append((dst, old))
        except BaseException:
            for dst, old in reversed(installed):
                try:
                    if old is None:
                        dst.unlink(missing_ok=True)
                    else:
                        os.replace(old, dst)
                except OSError:
                    keep_backup = True
            if keep_backup:
                raise RuntimeError(f'有文件被占用，未能完整恢复。请关闭应用并重新安装。已保留备份 {stage}')
            raise
    finally:
        if not keep_backup and stage.parent == root and stage.resolve() == stage:
            shutil.rmtree(stage, ignore_errors=True)


def state(root: Path):
    return {'version': VERSION, 'python': list(sys.version_info[:3]),
            'files': {name: digest(root / name) for name in PINS}}


def already_installed():
    if not PY.is_file() or not READY.is_file():
        return False
    try:
        return state(ROOT) == json.loads(READY.read_bytes())
    except (OSError, ValueError):
        return False


@contextmanager
def install_lock():
    import msvcrt
    with (HOME / 'install.lock').open('a+b') as fp:
        fp.seek(0)
        try:
            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError('另一个安装窗口正在工作。请等它完成。') from None
        try:
            yield
        finally:
            fp.seek(0)
            msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)


def run(*args, env=None):
    subprocess.run(list(map(str, args)), check=True, cwd=ROOT, env=env)


def dependencies():
    sys.path.insert(0, str(SOURCE / 'scripts'))
    from zip_duet import prepare_duet
    prepare_duet(ROOT)
    if not PY.is_file():
        run(UV, 'venv', '--python', sys.executable, '--no-project', '.venv')
    run(UV, 'pip', 'install', '--python', PY, '--default-index', 'https://pypi.org/simple',
        '--only-binary', 'ncls', '--link-mode', 'hardlink',
        '-r', 'scripts/cpu.txt', '-r', 'requirements.txt')
    run(UV, 'pip', 'check', '--python', PY)


def validate():
    # Test with a throwaway profile, never with a previous installation's library.
    with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
        env = dict(os.environ, PIANOSCORE_DATA=scratch, QT_QPA_PLATFORM='offscreen')
        run(PY, '-I', '-B', '-X', 'utf8', '-c',
            'import torch, torchaudio, duet, transkun.ModelTransformer, cv2, onnxruntime, '
            'verovio, mido, pypdfium2, PySide6, numpy, scipy', env=env)
        run(PY, '-I', '-B', '-X', 'utf8', 'app/gui.py', '--self-check', env=env)
        if not (Path(scratch) / 'logs/self-check.txt').is_file():
            raise RuntimeError('界面自检未完成，请检查 Windows 运行库。')


def shortcuts(check):
    """Create shortcuts via Windows special folders. Never replace unrelated links."""
    program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    script = r"""
$ErrorActionPreference='Stop'
$ws=New-Object -ComObject WScript.Shell
$base=$env:MT_APP
$exe=Join-Path $base '.venv\Scripts\pythonw.exe'
$script=Join-Path $base 'scripts\start_windows.py'
if ($env:MT_TEST_LINKS) {
    $folders=@($env:MT_TEST_LINKS)
} else {
    $folders=@($ws.SpecialFolders.Item('Desktop'), $ws.SpecialFolders.Item('Programs'))
}
foreach ($dir in $folders) {
    if (-not $dir) { continue }
    $path=Join-Path $dir '音乐小偷.lnk'
    foreach ($title in '音乐小偷', '音乐小偷 (ZIP)') {
        $path=Join-Path $dir ($title+'.lnk')
        $link=$ws.CreateShortcut($path)
        if (!(Test-Path -LiteralPath $path) -or
            ($link.TargetPath -and $link.TargetPath.StartsWith($env:MT_BASE+'\',
                [StringComparison]::OrdinalIgnoreCase))) {break}
        $link=$null
    }
    if (!$link) {throw 'Shortcut name conflict'}
    $link.TargetPath=$exe
    $link.Arguments='-I -B -X utf8 "'+$script+'"'
    $link.WorkingDirectory=$base
    $link.IconLocation=(Join-Path $base 'packaging\icon.ico')+',0'
    $link.Description='音乐小偷 · 钢琴转谱与编辑'
    $link.Save()
    if (!(Test-Path -LiteralPath $path) -or $ws.CreateShortcut($path).TargetPath -ne $exe) {
        throw 'Shortcut verification failed'
    }
}
"""
    with tempfile.TemporaryDirectory(dir=ROOT) as scratch:
        env = dict(os.environ, MT_APP=str(ROOT), MT_BASE=str(HOME),
                   MT_TEST_LINKS=scratch if check else '')
        run(program, '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script, env=env)


def finish():
    READY.write_text(json.dumps(state(ROOT)), encoding='utf-8')
    # Clean only known downloads. An unrelated archive is never a cache entry.
    cache = ROOT / '.setup'
    if cache.is_dir() and cache.resolve().parent == ROOT.resolve():
        for name in ('duet.zip', 'pianovid.zip', 'MuseScore.msi',
                     'fluidsynth-v2.6.4-win10-x64-cpp11.zip',
                     'mediapipe-0.10.32-py3-none-win_amd64.whl',
                     'basic_pitch-0.4.0-py2.py3-none-any.whl', 'homr-1.0.0-py3-none-any.whl'):
            p = cache / name
            if p.is_file() and not p.is_symlink():
                try:
                    p.unlink()
                except OSError:
                    pass


def install(check=False):
    if sys.platform != 'win32' or sys.version_info[:3] != (3, 11, 18) or sys.maxsize < 2**32:
        raise RuntimeError('请使用 ZIP 根目录中的「一键安装.cmd」。')
    if not UV.is_file() or ROOT.resolve().parent != HOME.resolve():
        raise RuntimeError('安装路径异常，请从 ZIP 内的完整目录启动。')
    with install_lock():
        print('[2/6] 核对应用文件')
        ROOT.mkdir(exist_ok=True)
        copy_source(SOURCE, ROOT)
        warm = already_installed()
        print('[3/6] 准备 CPU 制谱环境和 DuET')
        if not warm:
            dependencies()
        print('[4/6] 安装并校验离线模型、MuseScore、音色和视频工具')
        run(PY, '-I', '-B', '-u', '-X', 'utf8', 'scripts/components.py', '--prepare')
        print('[5/6] 在空白曲库中检查界面、制谱引擎和组件')
        validate()
        print('[6/6] 验证快捷方式' if check else '[6/6] 创建桌面与开始菜单快捷方式')
        shortcuts(check)
        finish()
    if check:
        print('验证完成，未更改桌面或开始菜单。')
    else:
        print('安装完成。以后可从桌面直接启动。')
        subprocess.Popen([str(PY.with_name('pythonw.exe')), '-I', '-B', '-X', 'utf8',
                          str(ROOT / 'scripts/start_windows.py')], cwd=ROOT)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    try:
        install(parser.parse_args().check)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print('安装中断：', error, file=sys.stderr)
        sys.exit(1)
