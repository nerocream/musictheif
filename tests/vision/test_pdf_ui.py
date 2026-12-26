"""Offscreen verification with a supplied local piano score, no sound output."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time
import traceback
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def check(options, temp):
    source = options.project.resolve()
    performance = options.performance.resolve() if options.performance else None
    screens = options.screens.resolve() if options.screens else None
    target = options.app.resolve()
    os.environ.update(QT_QPA_PLATFORM='offscreen', PIANOSCORE_DATA=str(temp))
    os.chdir(target)
    sys.path.insert(0,str(target/'app'))
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QFileDialog
    from engine import fingerprint
    from ui.common import setup_app
    from ui.main import Window
    from ui.jobs import Task
    from ui.library import file_filter, origin_of, projects
    from ui.removal import inspect
    from ui.sheetreview import SheetReview
    app = setup_app()
    errors = []

    def fail(typ, ex, tb):
        errors.append(ex)
        traceback.print_exception(typ,ex,tb)
    sys.excepthook = fail
    def pump(ms=150):
        end = time.perf_counter()+ms/1000
        while time.perf_counter()<end:
            app.processEvents()
            if errors:
                raise errors[0]
            if app.activeModalWidget():
                raise RuntimeError(app.activeModalWidget().windowTitle())
            time.sleep(.004)
    def shot(widget,name):
        pump()
        if screens:
            screens.mkdir(exist_ok=True,parents=True)
            assert widget.grab().save(str(screens/(name+'.png')))
    def copy_project(src,name,files):
        dest = temp/'output'/name/src.name
        dest.mkdir(parents=True)
        for file in files:
            p=src/file
            if p.is_file():
                shutil.copyfile(p,dest/file)
            elif p.is_dir():
                shutil.copytree(p,dest/file)
        meta=json.loads((src/'run.json').read_text('utf8'))
        meta['output']=str(dest)
        (dest/'run.json').write_text(json.dumps(meta,ensure_ascii=False),'utf8')
        return dest

    common=['score.musicxml','score.mid','score.mscz','score.pdf']
    folder=copy_project(source,'PDF',common+['scorevideo'])
    other=copy_project(performance,'演奏',common+['performance.mid']) if performance else None
    files=[folder/f for f in common+['run.json','scorevideo/evidence.zip']]
    protected=[fingerprint(p) for p in files]
    task=Task(dict(src='score.pdf'),'score.pdf')
    for msg in ('PDF · 第 1 / 6 页','homr · 谱行 12 / 32','正在对照 PDF','MuseScore 正在生成'):
        before=task.pct
        task.message(msg)
        assert task.pct>before
    assert '*.pdf' in file_filter()
    with patch('credentials.read_key',return_value=''):
        w=Window(data=temp)
        try:
            w.show()
            w.resize(1050,700)
            shot(w,'home')
            assert any(f==folder and origin_of(m)=='PDF 乐谱' for f,m in projects(w))
            w.open_score(folder)
            d=w.detail
            pump(450)
            assert d.sheet_stem==folder/'score' and d.stem==d.sheet_stem
            assert d.match_pdf.isVisible() and 'PDF' in d.sheet_compare.text()
            assert d.duration_title.text()=='原 PDF 页数'
            assert '视频' not in d.desc.text() and '画面' not in d.versions.currentText()
            inspect(w,folder)
            shot(w,'detail')
            d.expand_info(True)
            shot(w,'extra')
            assert d.sheet_summary.isVisible() and '原 PDF' in d.sheet_summary.text()
            assert not d.cloud_title.isVisible()
            d.expand_info(False)
            dlg=SheetReview(d)
            dlg.show()
            pump()
            dlg.only.setChecked(False)
            assert dlg.is_pdf and dlg.stem==folder/'score'
            assert dlg.choice.count()>=len(dlg.bars)
            for index in (0,len(dlg.bars)//2,len(dlg.bars)-1):
                dlg.choice.setCurrentIndex(index)
                pump()
                assert dlg.left.picture and dlg.right.picture,(index,dlg.time.text())
                assert '原 PDF 第' in dlg.time.text() and '秒' not in dlg.time.text()
                assert not dlg.original.isVisible()
            dlg.choice.setCurrentIndex(min(4,len(dlg.bars)-1))
            shot(dlg,'compare')
            dlg.jump()
            assert dlg.target==(d.stem,dlg.choice.currentIndex())
            assert not dlg.docs
            if other:
                path=d.meta['source']
                with patch('ui.pdfpair._choose_midi',return_value=other/'performance.mid'),patch.object(w,'submit') as send:
                    d.match_pdf.click()
                    assert send.call_args.args[0]==[path] and send.call_args.kwargs['reference_midi']==str(other/'performance.mid')
                w.open_score(other)
                pump(380)
                assert d.match_pdf.isVisible() and 'PDF' in d.match_pdf.text()
                with patch.object(QFileDialog,'getOpenFileName',return_value=(path,'')),patch.object(w,'submit') as send:
                    d.match_pdf.click()
                    assert send.call_args.args[0]==[path] and send.call_args.kwargs['reference_midi']==str(other/'performance.mid')
                w.open_score(folder)
                pump(350)
            w.show_review()
            assert w.review_page and w.review_page.folder==folder
            # Engraving and painting are separate Qt events. A busy machine
            # may still be in the first event after the old 500 ms deadline.
            sheet=w.review_page.sheet
            limit=time.perf_counter()+8
            while not sheet.positions:
                assert time.perf_counter()<limit,(sheet.message,sheet.range,sheet.timer.isActive())
                pump(35)
            assert w.review_page.folder==folder and sheet.positions
            w.show_score()
            pump()
            assert [fingerprint(p) for p in files]==protected
            print('PASS PDF UI: file filter, project, progress, pairing, side-by-side, jump, editor, removal guard, original integrity')
        finally:
            w.close()
            QThreadPool.globalInstance().waitForDone(15000)
            pump()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--project',type=Path,required=True)
    parser.add_argument('--performance',type=Path)
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--screens',type=Path)
    with TemporaryDirectory(dir=ROOT/'.build',prefix='pdf-ui-') as tmp:
        check(parser.parse_args(),Path(tmp))
