"""Provision manifest-pinned files for the source checkout, or verify them offline."""
import argparse
from contextlib import contextmanager
import hashlib
from http.client import IncompleteRead, RemoteDisconnected
import importlib.metadata as metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / '.setup'
MANIFEST = json.loads((ROOT / 'config/components.json').read_bytes())
DOWNLOADS = {x['file']: x for x in json.loads((ROOT / 'config/downloads.json').read_bytes())}
GROUPS = {
    'score': ('musescore',),
    'audio': ('ffmpeg', 'transkun', 'comparison', 'duet'),
    'playback': ('piano',),
    'sheet': ('homr',),
    'hands': ('pianolite_code', 'keynet', 'pianolite', 'mediapipe'),
    'links': ('yt_dlp', 'deno'),
}
WHEELS = {
    'homr': ('homr/1.0.0', 'homr-1.0.0-py3-none-any.whl',
             '99085af8454d4e5dcc942feb6b1dbb937b79a0f133f478d12e81ae226548d54b'),
    'comparison': ('basic-pitch/0.4.0', 'basic_pitch-0.4.0-py2.py3-none-any.whl',
                   MANIFEST['comparison']['wheel_sha256']),
    'mediapipe': ('mediapipe/0.10.32', 'mediapipe-0.10.32-py3-none-win_amd64.whl',
                  MANIFEST['mediapipe']['wheel_sha256']),
}
FLUID = 'fluidsynth-v2.6.4-win10-x64-cpp11.zip'
FLUID_HASH = 'c61d0a5df1228b67efed6d7265ca51075153f6d7edb5d38bbb5fc4b806282ac4'


def files(key):
    entry = MANIFEST[key]
    if 'path' in entry:
        return {entry['path']: entry['sha256']}
    return {entry['directory'] + '/' + f: sha for f, sha in entry['files'].items()}


def valid(path, digest):
    if not path.is_file():
        return False
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() == digest


def checked_target(name):
    path = ROOT / name
    if not path.resolve().is_relative_to(ROOT) or path.relative_to(ROOT).parts[0] not in (
            '.setup', 'models', 'tools'):
        raise ValueError(f'Unexpected destination {name}')
    return path


@contextmanager
def output(path, digest):
    """Publish only complete, verified files. Never replace a conflicting local copy."""
    checked_target(path)
    if path.exists():
        raise ValueError(f'Inspect existing file before retrying: {path.relative_to(ROOT)}')
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        yield tmp
        if not valid(tmp, digest):
            raise ValueError(f'SHA-256 mismatch: {path.name}')
        tmp.rename(path)
    finally:
        tmp.unlink(missing_ok=True)


def transfer(url, dst):
    request = Request(url, headers={'User-Agent': 'musictheif-components/1'})
    with urlopen(request, timeout=120) as res, dst.open('wb') as stream:
        if urlsplit(res.url).scheme != 'https':
            raise ValueError('HTTPS required after redirect')
        size = int(res.headers.get('Content-Length') or 0)
        received, report = 0, 16 * 1024**2
        while block := res.read(1024**2):
            stream.write(block)
            received += len(block)
            if received >= report:
                total = f' / {size / 1024**2:.0f}' if size else ''
                print(f'    {received / 1024**2:.0f}{total} MiB', flush=True)
                report += 16 * 1024**2
        if size and received != size:
            raise IncompleteRead(b'', size - received)


def fetch(url, path, digest):
    if valid(path, digest):
        return path
    print('  Download', path.name, flush=True)
    if urlsplit(url).scheme != 'https':
        raise ValueError('HTTPS required')
    with output(path, digest) as temp:
        transfer(url, temp)
    return path


def download(name):
    item = DOWNLOADS[name]
    return fetch(item['url'], CACHE / Path(name).name, item['hash'])


def wheel(key):
    project, name, digest = WHEELS[key]
    path = CACHE / name
    if not valid(path, digest):
        with urlopen(f'https://pypi.org/pypi/{project}/json', timeout=30) as res:
            links = [x['url'] for x in json.load(res)['urls']
                     if x['filename'] == name and x['digests']['sha256'] == digest
                     and urlsplit(x['url']).hostname == 'files.pythonhosted.org']
        if len(links) != 1:
            raise ValueError(f'Pinned wheel not found: {name}')
        fetch(links[0], path, digest)
    return path


def unpack(archive, member, path, digest):
    # Read one known member into a fixed destination. Never extract a whole archive.
    with ZipFile(archive) as z:
        matches = [n for n in z.namelist() if n == member or n.endswith('/' + member)]
        if len(matches) != 1 or z.getinfo(matches[0]).file_size > 1024**3:
            raise ValueError(f'Unexpected archive layout for {member}')
        with output(path, digest) as temp:
            with z.open(matches[0]) as src, temp.open('wb') as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)


def package_file(dist, suffix, path, digest):
    pkg = metadata.distribution(dist)
    for f in pkg.files or ():
        if f.name.endswith(suffix) and valid(pkg.locate_file(f), digest):
            with output(path, digest) as temp:
                shutil.copyfile(pkg.locate_file(f), temp)
            return
    raise ValueError(f'Cannot find a matching {path.name} in {dist}')


def musescore():
    target = checked_target('tools/mscore-dist/MuseScore 4')
    if target.exists():
        raise ValueError('Inspect tools/mscore-dist/MuseScore 4 before retrying')
    if sys.platform != 'win32':
        raise ValueError('Windows x64 required for MSI extraction')
    archive = download('.setup/MuseScore.msi')
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=CACHE) as scratch:
        dest = Path(scratch)
        msi = Path(os.environ['SystemRoot']) / 'System32/msiexec.exe'
        # MSI expects quotes around the property value, not around TARGETDIR=...
        # list2cmdline would quote the entire argument for a profile with spaces.
        command = subprocess.list2cmdline([str(msi), '/a', str(archive), '/qn', '/norestart'])
        subprocess.run(command + ' TARGETDIR="' + str(dest) + '"', executable=str(msi),
                       shell=False, check=True, timeout=600)
        extracted = dest / 'MuseScore 4'
        if not valid(extracted / 'bin/MuseScore4.exe', MANIFEST['musescore']['sha256']):
            raise ValueError('Unexpected MuseScore MSI content')
        extracted.rename(target)


def homr_weight(path, digest):
    # The upstream checkpoints are individually zipped, with hashes pinned
    # in the manifest for the uncompressed files.
    url = 'https://github.com/liebharc/homr/releases/download/onnx_checkpoints/'
    CACHE.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=CACHE) as scratch:
        archive = Path(scratch) / (path.stem + '.zip')
        transfer(url + archive.name, archive)
        unpack(archive, path.name, path, digest)


def prepare(key, name, digest):
    path = checked_target(name)
    if valid(path, digest):
        return
    if path.exists():
        raise ValueError(f'Existing file does not match the manifest: {name}')
    if name in DOWNLOADS:
        item = DOWNLOADS[name]
        fetch(item['url'], path, digest)
    elif key == 'musescore' or name.endswith('/MS Basic.sf3'):
        musescore()
    elif key == 'transkun':
        package_file('transkun', path.name, path, digest)
    elif key == 'ffmpeg':
        package_file('imageio-ffmpeg', '.exe', path, digest)
    elif key == 'piano':
        url = 'https://github.com/FluidSynth/fluidsynth/releases/download/v2.6.4/' + FLUID
        unpack(fetch(url, CACHE / FLUID, FLUID_HASH), 'bin/' + path.name, path, digest)
    elif key == 'deno':
        unpack(download('tools/vision-download/deno.zip'), 'deno.exe', path, digest)
    elif key == 'pianolite_code':
        unpack(download('tools/vision-download/pianovid.zip'),
               path.relative_to(ROOT / MANIFEST[key]['directory']).as_posix(), path, digest)
    elif key == 'mediapipe' and path.suffix == '.task':
        fetch(MANIFEST[key]['model'], path, digest)
    elif key == 'homr' and path.suffix == '.onnx':
        homr_weight(path, digest)
    elif key in WHEELS:
        member = path.relative_to(ROOT / MANIFEST[key]['directory']).as_posix()
        unpack(wheel(key), member, path, digest)
    else:
        raise ValueError(f'No source for {name}')


def prepare_with_retry(key, name, digest):
    for attempt in range(3):
        try:
            return prepare(key, name, digest)
        except (URLError, IncompleteRead, RemoteDisconnected, TimeoutError, ConnectionError) as exc:
            if attempt == 2 or (isinstance(exc, HTTPError) and exc.code not in (408, 500, 502, 503, 504)):
                raise
            print(f'  网络中断，重试 {key} ({attempt + 1}/2)…', flush=True)
            time.sleep(2 ** (attempt + 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prepare', action='store_true',
                        help='Fetch missing files from upstream and extract the verified MSI on Windows')
    parser.add_argument('--groups', nargs='+', choices=GROUPS, default=list(GROUPS))
    args = parser.parse_args()
    errors = 0
    for group in args.groups:
        for key in GROUPS[group]:
            missing = []
            for name, digest in files(key).items():
                if args.prepare:
                    try:
                        prepare_with_retry(key, name, digest)
                    except Exception as exc:
                        print(f'{key}: {type(exc).__name__} while preparing {name}', file=sys.stderr)
                        if isinstance(exc, HTTPError):
                            print(f'上游服务返回 HTTP {exc.code}，请检查网络或稍后重试。', file=sys.stderr)
                        if isinstance(exc, subprocess.CalledProcessError):
                            print(f'Windows Installer 退出码 {exc.returncode}', file=sys.stderr)
                        if isinstance(exc, (ValueError, metadata.PackageNotFoundError)):
                            print(str(exc), file=sys.stderr)
                        errors += 1
                        break
                if not valid(checked_target(name), digest):
                    missing.append(name)
            else:
                if missing:
                    print(f'{key}: {len(missing)} missing or invalid. First: {missing[0]}')
                    errors += 1
                else:
                    print(f'{key}: OK')
    if errors:
        print('See docs/DEVELOPMENT.md for prerequisites and manual setup.', file=sys.stderr)
    return int(bool(errors))


if __name__ == '__main__':
    sys.exit(main())
