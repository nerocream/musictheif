"""Exercise the real reader/editor on isolated silent, mixed and cropped imports."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import time
import traceback
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def check(opt,tmp):
    os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=str(tmp))
    target=opt.app.resolve()
    for name in ('screens','silent','combined','partial'):
        value=getattr(opt,name)
        if value:setattr(opt,name,value.resolve())
    # Use the same relative font paths that the desktop launcher supplies.
    os.chdir(target)
    sys.path.insert(0,str(target/'app'))
    from PySide6.QtCore import QTimer,QThreadPool
    from ui.common import setup_app
    from ui.main import Window
    from ui.sheetreview import SheetReview
    from ui.library import ImportOptions
    from ui.removal import _check_contents
    from engine import fingerprint
    app=setup_app()
    failures=[]
    def hook(cls,error,tb):
        failures.append(error)
        traceback.print_exception(cls,error,tb)
    sys.excepthook=hook
    def pump(delay=.25):
        end=time.perf_counter()+delay
        while time.perf_counter()<end:
            app.processEvents()
            if failures:raise failures[0]
            if app.activeModalWidget():raise RuntimeError(app.activeModalWidget().windowTitle())
            time.sleep(.004)
    def screen(widget,name):
        pump()
        if opt.screens:
            opt.screens.mkdir(exist_ok=True,parents=True)
            assert widget.grab().save(str(opt.screens/(name+'.png')))
    with patch('credentials.read_key',return_value=''):
        w=Window(data=tmp)
        try:
            w.show()
            w.resize(1060,700)
            screen(w,'home')
            w.resize(920,590)
            screen(w,'home-small')
            options=ImportOptions(w)
            options.show()
            screen(options,'import')
            options.reject()
            for tag in ('silent','combined','partial'):
                src=getattr(opt,tag)
                if not src:continue
                folder=tmp/'output'/tag/src.name
                shutil.copytree(src,folder)
                meta=json.loads((folder/'run.json').read_text('utf8'))
                meta['output']=str(folder)
                (folder/'run.json').write_text(json.dumps(meta,ensure_ascii=False),'utf8')
                protected=[folder/'score.musicxml',folder/'score.mscz',folder/'scorevideo/result.json']
                before=list(map(fingerprint,protected))
                w.resize(1240,795)
                w.open_score(folder)
                d=w.detail
                pump()
                assert d.sheet_stem and d.stem==folder/'score'
                _check_contents(folder,d.meta)
                screen(w,'detail-'+tag)
                d.versions.setCurrentIndex(d.versions.findData(str(d.sheet_stem)))
                d.expand_info(True)
                screen(w,'more-'+tag)
                w.transport.pause()
                optical=folder if tag=='silent' else folder/'scorevideo'
                assert d.work_folder==optical
                dlg=SheetReview(d)
                dlg.show()
                screen(dlg,'compare-'+tag)
                if tag=='partial':
                    assert dlg.skipped
                    dlg.choice.setCurrentIndex(dlg.choice.count()-1)
                    screen(dlg,'unread')
                    assert not dlg.locate.isEnabled() and not dlg.original.isVisible()
                    assert dlg.left.picture is not None and dlg.right.picture is None
                dlg.only.setChecked(False)
                for i in range(len(dlg.bars)):
                    dlg.choice.setCurrentIndex(i)
                    app.processEvents()
                    assert dlg.locate.isEnabled() and dlg.left.picture and dlg.right.picture,i
                dlg.reject()
                d.expand_info(False)
                def go():
                    current=app.activeModalWidget()
                    if not isinstance(current,SheetReview):
                        failures.append(AssertionError('review did not open'))
                        if current:current.reject()
                        return
                    current.only.setChecked(False)
                    current.choice.setCurrentIndex(1)
                    current.locate.click()
                QTimer.singleShot(60,go)
                d.open_sheet()
                pump()
                assert abs(w.transport.position-w.transport.line.bars[1])<.01
                if tag=='combined':assert w.transport.line.clock_source=='audio'
                w.show_review()
                pump(.45)
                assert w.review_page.folder==optical
                assert w.review_page.sheet.systems and w.review_page.sheet.positions
                screen(w,'editing-'+tag)
                w.show_score()
                pump()
                if tag=='combined':
                    d.versions.setCurrentIndex(0)
                    w.show_review()
                    pump()
                    assert w.review_page.folder==folder
                    w.show_score()
                if tag=='partial':
                    (folder/'scorevideo/evidence.zip').write_bytes(b'changed in test')
                    changed=SheetReview(d)
                    assert changed.left.picture is None
                    changed.reject()
                assert before==list(map(fingerprint,protected))
                print('PASS viewer, evidence, jump, editor and original integrity',tag)
                w.home()
                pump()
        finally:
            w.close()
            QThreadPool.globalInstance().waitForDone(15000)
            pump()


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--app',type=Path,default=ROOT)
    p.add_argument('--screens',type=Path)
    p.add_argument('--silent',type=Path,required=True)
    p.add_argument('--combined',type=Path,required=True)
    p.add_argument('--partial',type=Path)
    with TemporaryDirectory(dir=ROOT/'.build',prefix='sheet-ui-') as td:
        check(p.parse_args(),Path(td))
