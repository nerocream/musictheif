"""Drive the packaged Qt widgets and worker with temporary projects. No external API."""
import sys,os,time,shutil,json
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory

WORK=Path(__file__).resolve().parents[2]
BUNDLE=Path(sys.argv[sys.argv.index('--installed')+1]).resolve() if '--installed' in sys.argv else WORK/'dist/音乐小偷'
SRC=BUNDLE if '--package' in sys.argv or '--installed' in sys.argv else WORK
os.chdir(SRC)
sys.path.insert(0,str(SRC/'app'))
sys.path.append(str(Path(__file__).resolve().parent))
os.environ['QT_QPA_PLATFORM']='offscreen'
PROFILE=TemporaryDirectory(prefix='studio-prefs-',dir=WORK/'.build')
os.environ['PIANOSCORE_DATA']=PROFILE.name
from ui.common import setup_app,load_json,Qt
from ui.main import Window
from ui.review import Review
from PySide6.QtWidgets import QMessageBox,QDialog
from PySide6.QtCore import QTimer
from engine import fingerprint
from fingering.review import load
from ui.api import ApiPage
from responses import Settings
from test_responses import Mock

app=setup_app()
failures=[]
def failure(*args):
    import traceback
    traceback.print_exception(*args)
    failures.append(args[1])
sys.excepthook=failure

def wait(ok,seconds=30):
    end=time.monotonic()+seconds
    while True:
        app.processEvents()
        if failures:raise failures[0]
        if ok():return
        if time.monotonic()>end:raise TimeoutError('GUI timeout')
        time.sleep(.03)

def shot(w,name):
    for _ in range(3):app.processEvents()
    assert w.grab().save(str(Path(PROFILE.name)/(name+'.png')))


def test_api():
    with Mock() as mock:
        api=ApiPage()
        api.endpoint.setText(mock.url)
        api.key.setText('fake-for-loopback')
        api.fetch()
        wait(lambda:api.worker is None)
        assert api.models.count()==2 and api.models.currentIndex()==-1
        assert not api.models.currentText()
        api.models.setCurrentIndex(1)
        api.check()
        wait(lambda:api.worker is None)
        assert '正确' in api.status.text(),api.status.text()
        assert mock.bodies[-1]['model']==api.models.currentText()
        api.endpoint.setText('https://api.openai.com/v1/responses')
        assert not api.key.text() and not api.models.currentText()
        api.close()
    print('Qt settings, load models and opt-in picture test OK',flush=True)


def test_adjust(w):
    from ui.adjust import Adjust
    clip=sorted((WORK/'tests/vision/samples').glob('*.mp4'))[0]
    dialog=Adjust(w.detail,clip)
    dialog.show()
    wait(lambda:dialog.worker is None and dialog.canvas.frame is not None)
    assert not dialog.manual.isChecked() and dialog.go.isEnabled()
    dialog.custom.setChecked(True)
    dialog.offset.setValue(2.125)
    dialog.manual.setChecked(True)
    assert not dialog.go.isEnabled()
    points=load_json(clip.with_suffix('.json'))['corners']
    dialog.canvas.points=points[:]
    dialog.canvas.changed.emit()
    assert dialog.cal and dialog.go.isEnabled(),dialog.prompt.text()
    dialog.undo()
    assert dialog.cal is None and not dialog.go.isEnabled()
    dialog.manual.setChecked(False)
    dialog.cloud.setCurrentIndex(1)
    dialog.start()
    assert dialog.options==dict(offset=2.125,calibration=None,cloud=False)
    print('Advanced retry, optional calibration, offset and single-task offline mode OK',flush=True)

def test_review(w,base,previous):
    dest=base/'output/test/one'
    shutil.copytree(previous,dest)
    (dest/'vision/decisions.json').write_text('{"labels":{},"changes":[]}',encoding='utf8')
    # Exercise a finished task even on machines that still have the previous cache.
    meta=load_json(dest/'run.json')
    meta['video_removed']=True
    (dest/'run.json').write_text(json.dumps(meta,ensure_ascii=False),encoding='utf-8')
    orig={name:fingerprint(dest/name) for name in ('score.musicxml','performance.mid','score.pdf')}
    w.open_score(dest)
    assert w.stack.currentIndex()==4
    versions=w.detail.versions.count()
    assert versions>=2
    w.detail.versions.setCurrentIndex(0)
    w.detail.pages.turn(1)
    assert w.detail.pages.page==1
    ix=w.detail.versions.findData(str(w.detail.folder/'fingering_draft'))
    assert ix>0
    w.detail.versions.setCurrentIndex(ix)
    assert w.detail.stem.name=='fingering_draft'
    from ui.coverage import Coverage,intervals
    assert intervals(50,{'valid_ranges_s':[[.5,1.25],[1.5,1.75]]})[2]==[(0.,.5),(1.25,1.5),(1.75,2.)]
    view=Coverage(w.detail,dest,w.detail.meta['vision'])
    view.show()
    assert '可分析的键域' in view.notes.toPlainText()
    view.close()
    test_adjust(w)
    wait(lambda:not w.detail.pages.timer.isActive())
    shot(w,'score-exe')
    w.bar.tabs[2].click()
    dlg=w.review_page
    assert isinstance(dlg,Review) and w.stack.currentWidget() is dlg
    assert not dlg.available and dlg.media.isVisible() and dlg.fetch.isVisible()
    dlg.finger_tab.click()
    assert dlg.current and dlg.keymap.note==dlg.current['midi']
    w.resize(920,610)
    app.processEvents()
    assert not dlg.isWindow() and app.activeModalWidget() is None
    assert dlg.sheet.isVisible() and dlg.sheet.geometry().bottom()<dlg.media.geometry().top()
    assert dlg.picker.height()>=116
    shot(w,'review-exe')
    assert len(dlg.rows)==w.detail.meta['vision']['candidates']
    dlg.accept_candidate()
    dlg.choose('L2')
    dlg.advance()
    dlg.choose('')
    assert len(dlg.edits['labels'])==3
    dlg.revert()
    assert len(load(dest)[1]['labels'])==2
    dlg.step(1)
    assert dlg.keymap.note==dlg.current['midi']
    dlg.mode.setCurrentIndex(4)
    if w.detail.meta['vision'].get('cloud',{}).get('reviewed'):
        assert len(dlg.rows)==2
    dlg.mode.setCurrentIndex(5)
    assert dlg.rows
    dlg.toggle()
    assert dlg.edits['changes']
    dlg.toggle()
    dlg.mode.setCurrentIndex(0)
    dlg.export()
    wait(lambda:not dlg.busy_export,60)
    assert w.stack.currentWidget() is w.detail
    assert list((dest/'revisions').glob('*/score.pdf'))
    assert all(fingerprint(dest/name)==sha for name,sha in orig.items())
    w.open_score(dest)
    assert w.detail.versions.count()==versions+1
    print('Review without video, undo, candidate, manual, MIDI toggles, confirmation export and immutable source OK',flush=True)


def test_recall(w,work,paired,clip):
    folder=work/'output/review/temp'
    shutil.copytree(paired,folder)
    meta=load_json(folder/'run.json')
    meta['origin']=dict(method='download',url='https://www.bilibili.com/video/BV1Test00003/?p=1',site='B站',
                        id='BV1Test00003-P1',sha256=fingerprint(clip))
    meta['video_removed']=True
    (folder/'run.json').write_text(json.dumps(meta,ensure_ascii=False),encoding='utf8')
    def provide(url,emit,root):
        assert url==meta['origin']['url']
        return shutil.copyfile(clip,root/'playback.mp4'),meta['origin']
    original=fingerprint(folder/'vision/fingering.json')
    with patch('sources.download',side_effect=provide) as fetch:
        w.open_score(folder)
        w.show_review()
        dlg=w.review_page
        app.processEvents()
        assert dlg.fetch.isVisible() and not fetch.called
        dlg.fetch.click()
        wait(lambda:dlg.downloading is None)
        assert dlg.available,dlg.notice.text()
        wait(lambda:dlg.pix is not None)
        view=Path(dlg.report['video'])
        assert view.is_file() and view!=clip
        dlg.step(1)
        wait(lambda:dlg.pix is not None)
        w.show_score()
        wait(lambda:not view.exists())
        assert fetch.call_count==1 and not view.parent.exists()
    assert original==fingerprint(folder/'vision/fingering.json')
    assert fingerprint(clip)==meta['origin']['sha256']
    print('Explicit temporary playback, synchronized frames, automatic release and immutable local video OK',flush=True)


def more_formats(w,work,first):
    # Exercise the actual drop handler, queued imports and the same-task video retry.
    from PySide6.QtCore import QMimeData,QUrl,QPointF
    from PySide6.QtGui import QDropEvent
    from responses import save_settings
    from engine import DATA
    assert DATA.parent==WORK/'.build'
    save_settings(Settings(enabled=False))
    xml=work/'已有的 乐谱.musicxml'
    shutil.copyfile(first.dest/'score.musicxml',xml)
    payload=QMimeData()
    payload.setUrls([QUrl.fromLocalFile(str(f)) for f in (WORK/'tests/春日小练习.wav',xml)])
    event=QDropEvent(QPointF(50,50),Qt.CopyAction,payload,Qt.LeftButton,Qt.NoModifier)
    count=len(w.jobs.tasks)
    w.dropEvent(event)
    assert event.isAccepted() and len(w.jobs.tasks)==count+2
    wait(lambda:all(t.state in ('已完成','未完成') for t in w.jobs.tasks[-2:]),300)
    a,b=w.jobs.tasks[-2:]
    assert a.state==b.state=='已完成',(a.log[-2:],b.log[-2:])
    audio=load_json(a.dest/'run.json')
    old=load_json(b.dest/'run.json')
    assert audio['mode']=='media' and audio['performance']['note_ons']>100 and not audio.get('vision')
    assert old['mode']=='musicxml' and old['transkun'] is None and old['duet'] is None
    if a.args.get('vision'):assert '未配对' in a.notes[0]
    assert not b.notes and not w.detail.notice.isVisible()
    assert fingerprint(b.dest/'score.musicxml')==fingerprint(xml)
    print('Multi-file drop, WAV transcription and MusicXML rendering OK',flush=True)
    clip=sorted((WORK/'tests/vision/samples').glob('*.mp4'))[0]
    w.submit([clip.with_suffix('.mid')],video=str(clip),vision=True)
    wait(lambda:w.jobs.tasks[-1].state in ('已完成','未完成'),300)
    paired=w.jobs.tasks[-1]
    assert paired.state=='已完成',paired.log[-4:]
    meta=load_json(paired.dest/'run.json')
    assert meta['vision']['status']=='ready' and meta['mode']=='midi' and meta['transkun'] is None
    assert meta['vision']['candidates']>0 and meta['vision']['cloud']['status']=='disabled'
    original=fingerprint(paired.dest/'score.pdf')
    assert w.detail.folder==paired.dest
    w.detail.retry.click()
    assert w.jobs.tasks[-1] is not paired
    wait(lambda:w.jobs.tasks[-1].state in ('已完成','未完成'),240)
    repeated=w.jobs.tasks[-1]
    assert repeated.state=='已完成',repeated.log[-4:]
    new=load_json(repeated.dest/'run.json')
    assert new['vision']['status']=='ready' and repeated.dest!=paired.dest
    assert new['requested']['vision'] and not new['requested']['sheet'] and not new['requested']['waterfall']
    assert not any('瀑布流' in note or '五线谱' in note for note in repeated.notes)
    assert set(new['timings'])=={'vision'} and new['vision']['candidates']==meta['vision']['candidates']
    assert original==fingerprint(repeated.dest/'score.pdf')==fingerprint(paired.dest/'score.pdf')
    test_recall(w,work,paired.dest,clip)
    print('Paired MIDI and video, visual-only retry, stable candidates and identical originals OK',flush=True)


def test_abort_video(w):
    video=WORK/'tests/春日小练习.mp4'
    before=fingerprint(video)
    index=w.jobs.add('https://www.bilibili.com/video/BV1Test00003/?p=1',local_copy=str(video),cloud=False)
    wait(lambda:w.jobs.active==index and w.jobs.scratch is not None)
    holder=Path(w.jobs.scratch.name)
    sample=holder/'interrupted'
    sample.mkdir()
    (sample/'movie.mkv.part').write_bytes(b'partial')
    w.jobs.cancel(index)
    wait(lambda:w.jobs.active<0)
    assert w.jobs.tasks[index].state=='已取消'
    assert not holder.exists() and before==fingerprint(video)
    print('Cancellation releases a partially populated job folder and preserves the selected file',flush=True)


def test_link_recovery(w):
    from engine import DATA
    from responses import save_settings
    from ui.jobs import Task
    assert DATA.parent==WORK/'.build'
    save_settings(Settings(enabled=False))
    url='https://www.bilibili.com/video/BV1Test00003/?p=1'
    task=Task(dict(src=url,vision=True,cloud=False),'模拟受限链接',state='未完成')
    task.message('模拟 HTTP 403')
    w.jobs.tasks.append(task)
    w.jobs.changed.emit()
    w.show_page(1)
    w.queue.table.selectRow(0)
    assert w.queue.current() is task and w.queue.associate.isVisible()
    video=WORK/'tests/春日小练习.mp4'
    with patch('PySide6.QtWidgets.QFileDialog.getOpenFileName',return_value=(str(video),'')):
        w.queue.associate.click()
    assert w.jobs.tasks[-1].args['local_copy']==str(video)
    wait(lambda:w.jobs.tasks[-1].state in ('已完成','未完成'),300)
    linked=w.jobs.tasks[-1]
    assert linked.state=='已完成',linked.log[-4:]
    meta=load_json(linked.dest/'run.json')
    assert meta['origin']['method']=='local' and meta['origin']['site']=='B站'
    assert meta['scene']['hands']=='absent' and 'vision' not in meta
    assert '演奏者的手' in linked.notes[0] and w.detail.notice_text.text()==linked.notes[0]
    assert (linked.dest/'score.pdf').is_file()
    assert Path(meta['source'])==video and fingerprint(video)==meta['origin']['sha256']
    assert not meta.get('video_removed') and not list(DATA.rglob('*.mkv'))
    assert not list((DATA/'input').rglob('*.mp4'))
    print('Simulated failed link, direct local source without copying, audio score fallback OK',flush=True)


def run(work):
    w=Window(data=work)
    w.resize(1160,780)
    w.show()
    for i in range(5):
        w.show_page(i)
        app.processEvents()
    w.home()
    from PySide6.QtWidgets import QAbstractButton, QLabel
    from PySide6.QtGui import QAction
    assert not w.homepage.recent.items and not w.jobs.tasks
    assert w.homepage.recent.empty.isVisible() and w.homepage.choose.isVisible()
    for cls in (QAbstractButton,QLabel,QAction):
        for item in w.findChildren(cls):
            assert '示例' not in item.text() and '春日小练习' not in item.text()
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtCore import QEvent
    with patch.object(w.homepage,'paste') as paste:
        w.keyPressEvent(QKeyEvent(QEvent.KeyPress,Qt.Key_V,Qt.ControlModifier))
        assert paste.call_count==1
    assert w.homepage.link.placeholderText()=='粘贴 B 站视频链接'
    w.homepage.link.setText('https://example.org')
    assert not w.homepage.go.isEnabled()
    w.homepage.link.setText('https://www.bilibili.com/video/BV1Test00003/?p=1')
    assert w.homepage.go.isEnabled() and 'B站' in w.homepage.hint.text()
    w.homepage.link.clear()
    w.homepage.highlight(True)
    assert '松开' in w.homepage.invite.text()
    w.homepage.highlight(False)
    midi=WORK/'tests/春日小练习.mid'
    w.submit([midi])
    wait(lambda:w.jobs.active==0)
    wait(lambda:len(w.jobs.tasks[0].log)>1)
    shot(w,'job-demo')
    w.jobs.cancel(0)
    wait(lambda:w.jobs.active<0)
    assert w.jobs.tasks[0].state=='已取消'
    test_abort_video(w)
    w.home()
    with patch('PySide6.QtWidgets.QFileDialog.getOpenFileNames',return_value=([str(midi)],'')):
        w.homepage.choose.click()
    wait(lambda:w.jobs.tasks[-1].state in ('已完成','未完成'),180)
    last=w.jobs.tasks[-1]
    assert last.state=='已完成',last.log[-4:]
    assert w.stack.currentIndex()==4
    assert w.detail.meta['performance']['note_ons']==181
    print('Cancelled first task, completed second via bundled engine',flush=True)
    if '--formats' in sys.argv:
        more_formats(w,work,last)
    if '--link-copy' in sys.argv:
        test_link_recovery(w)
    if '--clip' in sys.argv:
        from engine import DATA
        url='https://www.bilibili.com/video/BV1Test00004/?p=1'
        from responses import save_settings
        assert DATA.parent==WORK/'.build'
        save_settings(Settings(enabled=False))
        w.home()
        w.homepage.fingering.setChecked(True)
        w.homepage.link.setText(url)
        w.homepage.go.click()
        wait(lambda:w.jobs.active>=0 and w.jobs.scratch is not None)
        temporary=Path(w.jobs.scratch.name)
        assert temporary.exists()
        wait(lambda:w.jobs.tasks[-1].state in ('已完成','未完成'),600)
        last=w.jobs.tasks[-1]
        assert last.state=='已完成',last.log[-4:]
        assert w.detail.meta['vision']['status']=='ready',w.detail.meta['vision']
        assert not temporary.exists()
        assert w.detail.meta['video_removed'] and not Path(w.detail.meta['source']).exists()
        assert w.detail.meta['origin']['stream_sha256'] and not list(DATA.rglob('*.mkv'))
        print('Full clip, temporary download cleaned',last.dest,w.detail.meta['vision']['candidates'],flush=True)
        assert w.detail.meta['vision']['white_range']==[26,105]
        assert w.detail.meta['vision']['cloud']['status']=='disabled'
        assert w.detail.meta['vision']['candidates']>0
    versions=sorted((WORK/'output/bili-BV1Test00004-P1').glob('*/run.json'),reverse=True)
    source=next((p.parent for p in versions if load_json(p,{}).get('vision',{}).get('cloud',{}).get('reviewed')==2
                 and not (p.parent/'confirmed').exists()),None)
    if not source:
        if '--clip' not in sys.argv:raise ValueError('需要一份可复核的分谱样本')
        source=last.dest
    test_review(w,work,source)
    test_api()
    w.close()
    app.processEvents()
    assert w.detail.pages.doc is None
    if failures:raise failures[0]


if __name__=='__main__':
    with PROFILE,TemporaryDirectory(dir=WORK/'.build') as folder:
        run(Path(folder))
    print('PASS')
