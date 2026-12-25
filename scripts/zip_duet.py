"""Prepare the pinned DuET Python project without Git or a preinstalled package."""
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
import stat
from tempfile import TemporaryDirectory
from time import sleep
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile


COMMIT = 'ba5a21466fba4c70c60e851cff65ae47c96de963'
URL = f'https://codeload.github.com/wei-zeng98/DuET/zip/{COMMIT}'
# GitHub may recompress an archive. Pin the sorted, uncompressed source tree.
TREE_SHA256 = 'c2c270894b7688d25ba1be7b35f555eba878b3d8101526dca661a1d47d0db0f1'
LIMIT = 4 * 1024 * 1024
FILES = {
    'LICENSE', 'LICENSE-MODEL', 'README.md', 'THIRD_PARTY_NOTICES.md', 'pyproject.toml',
    'src/duet/vocabulary.json', 'src/duet/readable/README.md',
    *(f'src/duet/{s}.py' for s in (
        '__init__ __main__ assembly audio cli codec config engraving export features '
        'layers midi model pipeline score').split()),
    *(f'src/duet/readable/{s}.py' for s in (
        '__init__ config context gliss grid hands inputs keyfit layout meter musicxml '
        'notation pipeline quantize review runs spellfit spelling voices').split()),
}


def _verify(files):
    digest = sha256()
    for name in sorted(FILES):
        digest.update(name.encode('utf8') + b'\0' + sha256(files[name]).digest())
    if digest.hexdigest() != TREE_SHA256:
        raise ValueError('DuET 源文件与固定版本不一致。')
    return files


def _unpack(data):
    if len(data) > LIMIT:
        raise ValueError('DuET 源码包超过大小限制。')
    prefix = f'DuET-{COMMIT}/'
    with ZipFile(BytesIO(data)) as archive:
        if archive.comment and archive.comment != COMMIT.encode('ascii'):
            raise ValueError('DuET 提交号不匹配。')
        files = {}
        for entry in archive.infolist():
            if not entry.filename.startswith(prefix):
                raise ValueError('DuET 归档目录不匹配。')
            name = entry.filename[len(prefix):]
            if name not in FILES:
                continue  # Do not extract demos, test files or arbitrary ZIP paths.
            if name in files or entry.file_size > 128 * 1024:
                raise ValueError('DuET 归档包含重复或过大的文件。')
            files[name] = archive.read(entry)
    if files.keys() != FILES:
        raise ValueError('DuET 源码包缺少必要文件。')
    return _verify(files)


def _download():
    for attempt in range(3):
        try:
            with urlopen(Request(URL, headers={'User-Agent': 'musictheif-setup/1'}), timeout=45) as r:
                if not r.url.startswith('https://codeload.github.com/'):
                    raise ValueError('DuET 下载地址异常。')
                data = r.read(LIMIT + 1)
            return data, _unpack(data)
        except (OSError, HTTPException, BadZipFile):
            if attempt == 2:
                raise RuntimeError('DuET 下载失败，请检查网络后重试。') from None
            sleep(2 ** attempt)


def _kind(path):
    """Reject symbolic links and Windows junctions, including dangling links."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not (getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        if stat.S_ISDIR(info.st_mode):
            return 'dir'
        if stat.S_ISREG(info.st_mode):
            return 'file'
    raise ValueError('DuET 安装路径包含链接或特殊文件。')


def _existing(target):
    # setuptools leaves these two directories when building the local wheel.
    dirs = {'src', 'src/duet', 'src/duet/readable', 'build', 'src/duet_score.egg-info'}
    found = {}
    for folder in ('', 'src', 'src/duet', 'src/duet/readable'):
        if _kind(target / folder) != 'dir':
            raise ValueError('已有 DuET 源码目录不完整。')
        for path in (target / folder).iterdir():
            name = path.relative_to(target).as_posix()
            kind = _kind(path)
            if kind == 'dir' and name in dirs:
                continue
            if kind != 'file' or name not in FILES or path.stat().st_size > 128 * 1024:
                raise ValueError('已有 DuET 目录中存在意外文件，请另选安装目录。')
            found[name] = path.read_bytes()
    if found.keys() != FILES:
        raise ValueError('已有 DuET 源码不完整，请另选安装目录。')
    _verify(found)


def prepare_duet(root: Path) -> Path:
    """Verify or install a local checkout. Never overwrite a conflicting copy."""
    root = Path(root).resolve(strict=True)
    tools, cache = root / 'tools', root / '.setup'
    target, archive = tools / 'DuET', cache / 'duet.zip'
    for folder in (tools, cache):
        if _kind(folder) not in (None, 'dir'):
            raise ValueError('DuET 安装目录已被占用。')
    if _kind(target):
        _existing(target)
        return target
    raw = None
    if _kind(archive):
        if not archive.is_file() or archive.stat().st_size > LIMIT:
            raise ValueError('DuET 缓存文件异常。')
        try:
            files = _unpack(archive.read_bytes())
        except BadZipFile:
            raise ValueError('DuET 缓存无效，请检查 .setup/duet.zip。') from None
    else:
        raw, files = _download()
    tools.mkdir(exist_ok=True)
    cache.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=cache) as scratch:
        staging = Path(scratch) / 'DuET'
        for name, content in files.items():
            dest = staging / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
        if raw is not None:
            temp = Path(scratch) / 'duet.zip'
            temp.write_bytes(raw)
            temp.rename(archive)
        staging.rename(target)
    return target
