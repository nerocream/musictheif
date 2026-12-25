"""Exercise long Windows installation and score paths using local fixtures."""
import argparse
import hashlib
import io
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[1]


def check(app,folder,song):
    if not app.is_relative_to(ROOT/'.build') or not (app/'runtime/python311.dll').exists():
        raise ValueError('Use a private trial installation')
    sys.path.insert(0,str(app/'app'))
    tempfile.tempdir=str(folder)
    os.environ.update(PIANOSCORE_DATA=str(folder),SHIPU_JOB_TEMP=str(folder))
    from editor_location import affected,_interactive,editor_location
    from engine import executable
    from engrave import convert,editor_environment
    binary=executable('musescore')
    assert affected(binary)
    with editor_location(binary) as alias:
        assert not affected(alias) and alias.samefile(binary)
    assert binary.is_file() and not list(folder.glob('ms-path-*'))
    try:
        with editor_location(binary):
            raise InterruptedError('test cancellation')
    except InterruptedError:pass
    assert binary.is_file() and not list(folder.glob('ms-path-*'))
    sub=folder/'测试较长的中文文件名与存储位置 并保留原始谱面'
    sub.mkdir()
    source=song/'score.musicxml'
    digest=hashlib.sha256(source.read_bytes()).hexdigest()
    local=sub/'测试练习谱面文件 长名称.musicxml'
    local.write_bytes(source.read_bytes())
    project=local.with_suffix('.mscz')
    log=folder/'render.log'
    convert(binary,local,project,log)
    with zipfile.ZipFile(project) as z:assert z.testzip() is None
    for ext,header in (('.mid',b'MThd'),('.pdf',b'%PDF-'),('.wav',b'RIFF')):
        out=local.with_suffix(ext)
        convert(binary,project,out,log)
        with out.open('rb') as f:assert f.read(len(header))==header
        assert out.stat().st_size>100
    print('PASS long application and document paths, project, MIDI, PDF, WAV, cancellation cleanup')
    # Exercise the GUI helper's lifetime using a real, non-interactive conversion
    # in place of opening the editor window on the user's desktop.
    real_popen=subprocess.Popen
    invoked=[]
    second=sub/'helper.pdf'
    def convert_instead(command,**kwargs):
        editor,score=command
        assert editor.samefile(binary) and not affected(editor) and score==project
        proc=real_popen([editor,'-o',second,score],**kwargs,creationflags=subprocess.CREATE_NO_WINDOW)
        invoked.append(proc)
        return proc
    # The parent launches the helper with the application's Qt variables removed.
    with patch.dict(os.environ,editor_environment(),clear=True), \
            patch('subprocess.Popen',side_effect=convert_instead),patch('sys.stdout',io.TextIOWrapper(io.BytesIO())) as out:
        _interactive(project)
        assert out.buffer.getvalue()==b'1'
    assert [proc.returncode for proc in invoked]==[0], [proc.returncode for proc in invoked]
    assert second.read_bytes().startswith(b'%PDF')
    assert not list(folder.glob('ms-path-*'))
    assert hashlib.sha256(source.read_bytes()).hexdigest()==digest
    assert binary.is_file() and executable('musescore')==binary
    print('PASS isolated editor helper launch, original protected, no stale junctions')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--app',type=Path,required=True)
    p.add_argument('--song',type=Path,required=True)
    opt=p.parse_args()
    with tempfile.TemporaryDirectory(dir=ROOT/'.build',prefix='editor-') as td:
        check(opt.app.resolve(),Path(td),opt.song.resolve())
