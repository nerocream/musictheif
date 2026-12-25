"""Keep the editor's own resource path usable on Windows without copying it."""
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import mkdtemp


def affected(binary):
    # MuseScore 4.7.8 on Windows can abort before reading the document once
    # the program path needs 20 more UTF-8 bytes than UTF-16 code units.
    # Project names, library paths and output paths do not need modification.
    name=str(binary)
    return (sys.platform=='win32' and
            len(name.encode('utf8'))-len(name.encode('utf-16le'))//2>=20)


def _short_name(binary):
    import ctypes as c
    path=c.create_unicode_buffer(32768)
    length=c.windll.kernel32.GetShortPathNameW(str(binary),path,len(path))
    if 0<length<len(path):
        short=Path(path.value)
        if not affected(short) and short.samefile(binary):
            return short


@contextmanager
def editor_location(binary):
    """A local, temporary directory junction keeps all adjacent DLLs and resources."""
    binary=Path(binary).resolve()
    if not affected(binary):
        yield binary
        return
    short=_short_name(binary)
    if short:
        yield short
        return
    import _winapi
    root=binary.parent.parent
    temp=Path(mkdtemp(prefix='ms-path-')).resolve()
    link=temp/'resources'
    created=False
    try:
        alias=link/binary.parent.name/binary.name
        try:
            if affected(alias) or temp.is_relative_to(root):
                raise OSError('No suitable short path')
            _winapi.CreateJunction(str(root),str(link))
            created=True
            if (link.lstat().st_reparse_tag!=stat.IO_REPARSE_TAG_MOUNT_POINT or
                    link.resolve()!=root or not alias.samefile(binary)):
                raise OSError('Unexpected editor path')
        except (AttributeError,OSError) as exc:
            raise OSError('当前磁盘无法为 MuseScore 建立临时短路径。请将程序安装到较短的英文路径，曲库无需移动。') from exc
        yield alias
    finally:
        # Never recurse into a junction or delete its target. This temporary
        # directory was created exclusively by this invocation.
        with suppress(OSError):
            if created and link.lstat().st_reparse_tag==stat.IO_REPARSE_TAG_MOUNT_POINT:
                link.rmdir()
            temp.rmdir()


def launch_editor(binary,project,env):
    """The optional helper keeps the junction alive if the user closes the desktop first."""
    binary=Path(binary).resolve()
    project=Path(project).resolve()
    if not affected(binary):
        return subprocess.Popen([binary,project],env=env)
    root=Path(__file__).resolve().parents[1]
    python=root/'runtime/python.exe'
    if not python.is_file() and not (root/'runtime/python311.dll').exists():
        python=root/'.venv/Scripts/python.exe'
        if not python.is_file():python=Path(sys.executable).with_name('python.exe')
    helper=subprocess.Popen([python,'-I','-B','-S','-X','utf8',Path(__file__).resolve(),project],
                            env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    with helper.stdout as pipe:
        if pipe.read(1)!=b'1':
            raise OSError('无法从当前安装位置启动 MuseScore。请将程序安装到较短的英文路径，曲库无需移动。')
    return helper


def _interactive(project):
    # An isolated helper starts only the verified editor shipped with this copy.
    sys.path.insert(0,str(Path(__file__).resolve().parent))
    from engine import executable
    binary=executable('musescore')
    with editor_location(binary) as editor:
        proc=subprocess.Popen([editor,project],cwd=binary.parent,stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            sys.stdout.buffer.write(b'1')
            sys.stdout.buffer.flush()
        finally:
            proc.wait()


if __name__=='__main__':
    if len(sys.argv)!=2 or Path(sys.argv[1]).suffix.lower()!='.mscz':raise SystemExit(2)
    _interactive(Path(sys.argv[1]).resolve())
