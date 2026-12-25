"""End-to-end local import, engraving and PDF comparison using bundled binaries."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from xml.etree import ElementTree
import zipfile

ROOT=Path(__file__).resolve().parents[1]


def validate(job,mode):
    meta=json.loads((job/'run.json').read_text(encoding='utf8'))
    assert meta['mode']==mode and meta['status']=='complete'
    assert meta['score']['bars'] and meta['score']['pdf_pages']
    assert (job/'score.pdf').read_bytes().startswith(b'%PDF-')
    assert (job/'score.mid').read_bytes().startswith(b'MThd')
    assert ElementTree.parse(job/'score.musicxml').find('.//note') is not None
    with zipfile.ZipFile(job/'score.mscz') as archive:
        assert archive.testzip() is None
        assert any(n.endswith('.mscx') for n in archive.namelist())
    assert not list(job.rglob('*.partial*'))
    assert not list(job.rglob('*error.log'))
    print('PASS',mode,meta['score']['bars'],'bars,',meta['score']['pdf_pages'],'pages',flush=True)


def check(app,song,temp,match):
    os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=str(temp),SHIPU_JOB_TEMP=str(temp))
    os.chdir(app)
    sys.path.insert(0,str(app/'app'))
    from pipeline import process
    from engine import ROOT as imported,DATA
    assert imported==app and DATA==temp
    if (app/'runtime').exists():
        assert Path(sys.executable).resolve().is_relative_to(app/'runtime')
        assert not any(Path(p).is_relative_to(ROOT/'.venv') for p in sys.path)
    dest=temp/'输入 样本'
    dest.mkdir()
    xml=dest/'乐谱 音符.musicxml'
    pdf=dest/'乐谱 文档.pdf'
    midi=dest/'对应演奏.mid'
    for src,target in [(song/'score.musicxml',xml),(song/'score.pdf',pdf),(song/'performance.mid',midi)]:
        shutil.copyfile(src,target)
    def protected():
        return {f.name:hashlib.sha256(f.read_bytes()).digest() for f in dest.iterdir()}
    before=protected()
    opts=dict(device='cpu',vision=False,cloud=False,base=temp/'输出 目录',reuse=False)
    score=process(xml,**opts)
    validate(score,'musicxml')
    assert (score/'score.musicxml').read_bytes()==xml.read_bytes()
    printed=process(pdf,**opts)
    validate(printed,'pdf')
    if match:
        pair=process(pdf,reference_midi=midi,**opts)
        validate(pair,'pdf')
        assert pair!=printed
    subprocess.run([sys.executable,'-I','-B','-X','utf8',ROOT/'tests/vision/test_pdf_ui.py',
                    '--app',app,'--project',printed,'--performance',song],
                    cwd=app,check=True,timeout=180)
    assert before==protected()
    print('PASS no input file changed, output stays in the chosen folder',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,required=True)
    parser.add_argument('--song',type=Path,required=True)
    parser.add_argument('--match',action='store_true')
    args=parser.parse_args()
    with TemporaryDirectory(dir=ROOT/'.build',prefix='release-flow-') as folder:
        check(args.app.resolve(),args.song.resolve(),Path(folder),args.match)
