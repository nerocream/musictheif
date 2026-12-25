"""User-owned SoundFonts. No synth, GUI, or inference dependencies at startup."""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
from tempfile import NamedTemporaryFile
from time import monotonic

FORMATS = ('.sf2', '.sf3')
BUILTIN = 'ms-basic'


@dataclass(frozen=True)
class Voice:
    """The player receives a complete, immutable selection, never a library index."""
    path: Path | None = None
    digest: str = BUILTIN
    bank: int = 0
    program: int = 0

    def settings(self):
        return dict(source=self.digest, bank=self.bank, program=self.program)


@dataclass(frozen=True)
class Preset:
    bank: int
    program: int
    name: str


@dataclass(frozen=True)
class Source:
    digest: str
    name: str
    presets: tuple[Preset, ...]
    path: Path | None = None
    size: int = 0

    def choose(self, preset):
        return Voice(self.path, self.digest, preset.bank, preset.program)

    def find(self, bank, program):
        return next((p for p in self.presets if (p.bank, p.program)==(bank, program)), None)


# These are distinct presets in the pinned MS Basic.sf3 already in the application.
BASIC = Source(BUILTIN, 'MS Basic', (
    Preset(0, 0, '三角钢琴'),
    Preset(8, 0, '柔和三角钢琴'),
    Preset(0, 1, '明亮三角钢琴'),
    Preset(0, 2, '电声三角钢琴'),
    Preset(0, 3, '酒吧钢琴'),
    Preset(0, 4, '音叉电钢琴'),
    Preset(0, 5, 'FM 电钢琴'),
    Preset(8, 4, '失谐音叉电钢琴'),
    Preset(8, 5, '失谐 FM 电钢琴'),
))


def _presets(rows):
    if not isinstance(rows, list) or not 0 < len(rows) <= 65536:
        raise ValueError('没有找到可用的音色。')
    result = {}
    for bank, program, name in rows:
        if (type(bank) is not int or not 0 <= bank <= 16383 or
                type(program) is not int or not 0 <= program <= 127 or not isinstance(name, str)):
            raise ValueError('音源的预设信息无效。')
        name = ' '.join(name.split())[:80] or f'音色 {bank} / {program}'
        result.setdefault((bank, program), Preset(bank, program, name))
    # Present GM pianos and named piano variants first. Keep the complete bank
    # accessible, including instruments stored in non-standard slots.
    def order(p):
        piano = p.bank != 128 and (p.program < 6 or
            any(w in p.name.casefold() for w in ('piano','grand','steinway','钢琴','鋼琴')))
        return (not piano, p.bank, p.program)
    return tuple(sorted(result.values(), key=order))


def _probe(path, cancel):
    """Ask our actual native loader to enumerate the file outside the UI process."""
    from engine import ROOT, NO_WINDOW
    exe = ROOT/'runtime/python.exe'
    if not exe.is_file():
        exe = ROOT/'.venv/Scripts/python.exe'
    if not exe.is_file():
        exe = Path(sys.executable).with_name('python.exe')
    cmd = [exe,'-I','-B','-X','utf8',Path(__file__).resolve(),path]
    with subprocess.Popen(cmd,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          creationflags=NO_WINDOW) as p:
        deadline = monotonic()+90
        while True:
            try:
                output,_ = p.communicate(timeout=.2)
                break
            except subprocess.TimeoutExpired:
                if not (cancel and cancel.is_set()) and monotonic()<deadline:
                    continue
                p.kill()
                p.communicate()
                if cancel and cancel.is_set():
                    raise InterruptedError('已取消导入。')
                raise ValueError('音源检查超时，请确认文件完整。') from None
    if p.returncode:
        raise ValueError('无法读取音色。请检查 SoundFont 文件是否完整、格式是否受支持。')
    return _presets(json.loads(output))


def _header(stream):
    raw = stream.read(12)
    if len(raw)!=12 or raw[:4]!=b'RIFF' or raw[8:]!=b'sfbk':
        raise ValueError('文件内容不符合 SoundFont 格式，请选择有效的 SF2 或 SF3 文件。')
    size = os.fstat(stream.fileno()).st_size
    if size < 128 or struct.unpack_from('<I', raw, 4)[0] + 8 > size:
        raise ValueError('音源文件不完整，请重新获取。')
    stream.seek(0)
    return size


def _check_id(digest):
    if not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('音源编号无效。')


def _digest(src, cancel, target=None):
    h = sha256()
    while block := src.read(1024*1024):
        if cancel and cancel.is_set():
            raise InterruptedError('已取消导入。')
        h.update(block)
        if target is not None:
            target.write(block)
    return h.hexdigest()


class Library:
    """Only content-addressed local copies are managed. Original paths aren't stored."""
    def __init__(self, data):
        self.root = Path(data)/'soundfonts'

    def get(self, digest):
        if digest == BUILTIN:
            return BASIC
        _check_id(digest)
        meta = self.root/(digest+'.json')
        if meta.stat().st_size > 8*1024*1024:
            raise ValueError('音色列表无效。')
        entry = json.loads(meta.read_text(encoding='utf8'))
        name, size = entry['name'], entry['size']
        if not isinstance(name, str) or not name or Path(name).name!=name:
            raise ValueError('音源名称无效。')
        ext = Path(name).suffix.lower()
        if ext not in FORMATS or type(size) is not int or size < 128:
            raise ValueError('音源信息无效。')
        return Source(digest, name, _presets(entry['presets']), self.root/(digest+ext), size)

    def known(self, digest):
        try:
            return self.get(digest)
        except (OSError, IndexError, ValueError, TypeError, KeyError, RecursionError):
            return None

    def all(self):
        banks = [s for f in self.root.glob('*.json') if (s:=self.known(f.stem)) is not None]
        return [BASIC]+sorted(banks, key=lambda s:(s.name.casefold(),s.digest))

    def restore(self, settings):
        if isinstance(settings, dict):
            source = self.known(settings.get('source'))
            bank, program = settings.get('bank'), settings.get('program')
            if source and type(bank) is int and type(program) is int:
                preset = source.find(bank, program)
                if preset:
                    return source, preset
        return BASIC, BASIC.presets[0]

    def add(self, original, cancel=None):
        """Stream to a private staging file, validate, then publish with an atomic rename."""
        original = Path(original)
        ext = original.suffix.lower()
        if ext not in FORMATS:
            raise ValueError('只支持 SF2 和 SF3 音源文件。')
        if not original.is_file():
            raise ValueError('找不到音源文件。')
        self.root.mkdir(parents=True, exist_ok=True)
        staged = sidecar = None
        try:
            with original.open('rb') as src:
                size = _header(src)
                # A second import of a large bank should not need another full
                # file's worth of free space. New sizes take a single read.
                if any(p.stat().st_size==size for p in self.root.glob('*.sf?') if p.is_file()):
                    digest = _digest(src,cancel)
                    previous = self.known(digest)
                    if previous and previous.path.is_file():
                        with previous.path.open('rb') as existing:
                            if _digest(existing,cancel)==digest:
                                return previous, False
                    src.seek(0)
                with NamedTemporaryFile(dir=self.root, prefix='.import-', suffix=ext, delete=False) as tmp:
                    staged = Path(tmp.name)
                    digest = _digest(src,cancel,tmp)
                    if tmp.tell()!=size:
                        raise ValueError('音源在导入时发生了变化，请重试。')
            target = self.root/(digest+ext)
            if target.exists() and target.samefile(original):
                raise ValueError('请从音源库目录以外选择原始音源文件。')
            presets = _probe(staged,cancel)
            if cancel and cancel.is_set():
                raise InterruptedError('已取消导入。')
            entry = dict(name=original.name, size=size, presets=[
                [p.bank, p.program, p.name] for p in presets])
            with NamedTemporaryFile('w', encoding='utf8', dir=self.root, delete=False) as tmp:
                sidecar = Path(tmp.name)
                json.dump(entry, tmp, ensure_ascii=False)
            new_file = not target.exists()
            staged.replace(target)
            try:
                sidecar.replace(self.root/(digest+'.json'))
            except OSError:
                if new_file:target.unlink(missing_ok=True)
                raise
            return Source(digest, original.name, presets, target, size), True
        finally:
            for f in (staged, sidecar):
                if f is not None:
                    f.unlink(missing_ok=True)

    def remove(self, source):
        _check_id(source.digest)
        # Reconstruct the managed path instead of trusting a path supplied by the UI.
        item = self.get(source.digest)
        item.path.unlink(missing_ok=True)
        (self.root/(source.digest+'.json')).unlink(missing_ok=True)


if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from pianoplayer import Piano
    instrument = Piano(Voice(Path(sys.argv[1])), inspect=True)
    try:
        print(json.dumps(instrument.presets(), ensure_ascii=True))
    finally:
        instrument.close()
