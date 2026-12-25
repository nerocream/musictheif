"""Read an isolated completed video project through the production review widgets."""
import argparse
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time
import traceback
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def run(args,base):
    root=args.app.resolve()
    src=args.song.resolve()
    output=args.screens.resolve() if args.screens else None
    os.chdir(root)
    os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=str(base))
    sys.path.insert(0,str(root/'app'))
    from ui.main import Window
    from ui.library import ImportOptions
    from ui.common import setup_app,apply_theme,load_json
    from engine import fingerprint
    from PySide6.QtWidgets import QLabel
    from fingering.review import save_json
    from ui.removal import inspect
    app=setup_app()
    errors=[]
    def fail(*e):
        traceback.print_exception(*e)
        errors.append(e[1])
        if app.activeModalWidget():app.activeModalWidget().reject()
    sys.excepthook=fail
    def pump():
        for _ in range(7):
            app.processEvents()
            if errors:raise errors[0]
            time.sleep(.018)
    def shot(widget,name):
        pump()
        if name in ('conflict','strict') and page.available:
            deadline=time.monotonic()+15
            while not page.pix and time.monotonic()<deadline:
                pump()
            assert page.pix
        if output:
            output.mkdir(exist_ok=True,parents=True)
            assert widget.grab().save(str(output/(name+'.png')))
    task=base/'output'/'演奏片段'/'20261223-123000-mp4'
    shutil.copytree(src,task,ignore=shutil.ignore_patterns('decisions.json','revisions','confirmed'))
    meta=load_json(task/'run.json')
    assert meta['vision']['mediapipe']['deferred']>0
    meta.update(output=str(task),title='练习曲 · 指法复核',source=str(base/'原始.mp4'))
    meta['vision']['video']=meta['source']
    meta.pop('origin',None)
    meta.pop('video_removed',None)
    save_json(task/'run.json',meta)
    protect=[task/'vision/fingering.json',task/'score.musicxml',task/'fingering_draft.musicxml',task/'performance.mid']
    before=[fingerprint(p) for p in protect]
    win=Window([])
    win.resize(1320,836)
    win.show()
    pump()
    home=win.homepage
    assert home.fingering.isChecked() and home.bars.isChecked() and home.sheet.isChecked()
    home.fingering.click()
    home.bars.click()
    home.sheet.click()
    assert not home.fingering.isChecked() and '仅用音轨' in home.hint.text()
    local=sorted((ROOT/'tests/vision/samples').glob('*.mp4'))[0]
    shot(win,'import-audio')
    with patch.object(win.jobs,'add',return_value=0) as add,patch.object(win,'show_page'):
        win.submit([local])
        assert not any(add.call_args.kwargs[k] for k in ('vision','waterfall','sheet'))
        home.bars.click()
        win.submit([local])
        assert add.call_args.kwargs['waterfall'] and not add.call_args.kwargs['vision']
        home.fingering.click()
        assert load_json(win.pref_file)['vision']
        assert '手指' in home.fingering.toolTip() and '临时下载视频' in home.hint.text()
        home.sheet.click()
        home.link.setText('https://www.bilibili.com/video/BV1Test00004/')
        home.go.click()
        assert add.call_args.kwargs['vision']
        win.submit([local])
        assert add.call_args.kwargs['vision']
    shot(win,'import-fingers')
    options=ImportOptions(win)
    options.show()
    pump()
    assert options.compare.isChecked() and options.vision.isChecked()
    assert any('MediaPipe' in w.text() for w in options.findChildren(QLabel))
    shot(options,'options')
    options.compare.setChecked(False)
    assert not options.feedback.isEnabled()
    options.reject()
    plain=task.parent/'20261223-110000-mp4'
    plain.mkdir()
    for f in ('score.pdf','score.musicxml','score.mid','score.mscz','performance.mid'):
        shutil.copyfile(task/f,plain/f)
    record=dict(meta,source=str(local),output=str(plain),fingering=False)
    record.pop('vision')
    save_json(plain/'run.json',record)
    win.open_score(plain)
    pump()
    assert not win.detail.supplement.isHidden()
    assert win.transport.player.worker is None
    # Verify the Qt-owned PDF preview, including odd-width BGR rows.
    from ui.sheet import render_page
    from PySide6.QtGui import QImage,QPixmap
    doc=win.detail.pages.doc
    for pixels in (213,440,951):
        actual=render_page(doc,0,pixels)
        pg=doc[0]
        bitmap=pg.render(scale=pixels/pg.get_width())
        pic=bitmap.to_pil().convert('RGB')
        expected=QPixmap.fromImage(QImage(pic.tobytes(),pic.width,pic.height,
                          pic.width*3,QImage.Format_RGB888).copy())
        bitmap.close()
        pg.close()
        assert actual.toImage()==expected.toImage()
    with patch.object(win.jobs,'add',return_value=0) as add,patch.object(win,'show_page'):
        win.detail.supplement.click()
        assert add.call_args.kwargs['action']=='retry'
        assert Path(add.call_args.args[0])==plain
    win.library()
    win.collection.mode.setCurrentIndex(win.collection.mode.findData('video'))
    assert {p for p,_ in win.collection.items}=={task,plain}
    win.collection.mode.setCurrentIndex(win.collection.mode.findData('finger'))
    assert [p for p,_ in win.collection.items]==[task]
    win.collection.mode.setCurrentIndex(0)
    with patch('ui.library.load_json',side_effect=AssertionError):
        win.collection.reload()
    save_json(plain/'run.json',dict(record,title='更新后的乐谱'))
    win.collection.reload()
    assert next(h for p,h in win.collection.items if p==plain)['title']=='更新后的乐谱'
    assert not inspect(win,task).external
    # Links with optical analysis turned off may borrow the verified audio
    # alone for a manual check without enabling the video player.
    clone=task.parent/'20261223-105959-mkv'
    shutil.copytree(plain,clone)
    save_json(clone/'run.json',dict(record,source=str(base/'gone.mkv'),output=str(clone),
            origin=dict(method='download',site='B站',id='BV1Test00003-P1',
            url='https://www.bilibili.com/video/BV1Test00003/?p=1',audio_only=True,audio_sha256='x'),
            video_removed=True))
    win.open_score(clone)
    assert '取回视频' in win.detail.supplement.text()
    win.show_review()
    pump()
    editor=win.review_page
    assert editor.audio_only and not editor.available and editor.audio.isHidden()
    from contextlib import contextmanager
    released=[]
    @contextmanager
    def borrow(*args,**kwargs):
        assert kwargs['audio_only'] and kwargs['verify']['audio_sha256']=='x'
        try:yield local,{}
        finally:released.append(True)
    with patch('ui.review.temporary_video',borrow):
        editor.fetch.click()
        for _ in range(30):
            pump()
            if not editor.downloading:break
        assert editor.original==local and not editor.audio.isHidden() and not editor.available
        assert editor.video_toggle.isHidden() and editor.player.isHidden()
    win.home()
    pump()
    assert released and not editor.original and editor.audio.isHidden()
    win.open_score(task)
    pump()
    assert '指尖复核新增' in win.detail.insight.text()
    shot(win,'score')
    with patch.object(win.jobs,'add',return_value=0) as add:
        win.prefs['compare']=False
        # Verify the forwarding path without submitting an actual worker.
        with patch.object(win,'show_page'):
            win.detail.repeat()
        assert add.call_args.kwargs['compare'] is False
        win.prefs['compare']=True
    win.open_score(task)
    win.show_review()
    pump()
    page=win.review_page
    assert page.mode.findData('contact_conflict')>0
    page.mode.setCurrentIndex(page.mode.findData('contact_conflict'))
    pump()
    count=len(page.rows)
    assert count>=1 and not page.adopt.isEnabled()
    assert '指尖轨迹' in page.explanation.text()
    shot(win,'conflict')
    current=page.note.uid
    page.fingers['L2'].click()
    pump()
    assert page.model.choice(current)=='L2' and len(page.rows)==count-1
    if count==1:assert not page.explanation.text() and '已处理' in page.detail.text()
    page.revert()
    pump()
    assert page.model.choice(current) is None and len(page.rows)==count
    assert page.mode.currentData()=='contact_conflict'
    page.redo()
    pump()
    assert page.model.choice(current)=='L2' and page.mode.currentData()=='reviewed'
    page.mode.setCurrentIndex(page.mode.findData('pending'))
    k=next(i for i,r in enumerate(page.rows) if (r.get('contact') or {}).get('action')=='added')
    page.goto(k)
    pump()
    assert page.adopt.isEnabled() and '帧指尖' in page.explanation.text()
    choice=page.note.uid
    apply_theme('dark')
    win.resize(1136,720)
    shot(win,'strict')
    page.accept_candidate()
    pump()
    assert page.model.choice(choice)
    assert not inspect(win,task).external
    assert [fingerprint(p) for p in protect]==before
    win.close()
    from PySide6.QtCore import QThreadPool
    assert QThreadPool.globalInstance().waitForDone(12000)
    pump()
    print('PASS strict options, details, conflicts, manual labels, undo/redo, accepted suggestion and input integrity')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--app',type=Path,default=ROOT)
    p.add_argument('--song',type=Path,required=True)
    p.add_argument('--screens',type=Path)
    with TemporaryDirectory(dir=ROOT/'.build',prefix='strict-ui-') as tmp:
        run(p.parse_args(),Path(tmp))
