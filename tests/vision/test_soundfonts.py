"""Real RIFF import, playback, preferences and native SoundFont library regression."""
import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import traceback
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[2]
FONT2 = ROOT/'.venv/Lib/site-packages/pretty_midi/TimGM6mb.sf2'
FONT3 = ROOT/'tools/mscore-dist/MuseScore 4/sound/MS Basic.sf3'


def reject(fn, expected=(ValueError, OSError)):
    try:fn()
    except expected:return
    raise AssertionError('invalid operation was accepted')


def files(data):
    from engine import fingerprint
    from soundfonts import BASIC, Library, Voice
    from pianoplayer import Piano
    lib = Library(data)
    dest = data/'我的钢琴'
    dest.mkdir()
    local = dest/'演奏用 琴库.SF2'
    shutil.copyfile(FONT2,local)
    bank, new = lib.add(local)
    assert new and bank.path!=local and bank.size==local.stat().st_size
    assert lib.restore(bank.choose(bank.presets[2]).settings())==(bank,bank.presets[2])
    assert len(bank.presets)==136 and bank.presets[2].program==2
    with patch('soundfonts.NamedTemporaryFile',side_effect=AssertionError('duplicate copy')):
        assert lib.add(FONT2)==(bank,False)
    assert len(lib.all())==2
    local.rename(dest/'已移动.sf2')
    assert fingerprint(bank.path)==fingerprint(FONT2)
    shutil.copyfile(FONT3,dest/'MS Basic 全音色.sf3')
    other, new = lib.add(dest/'MS Basic 全音色.sf3')
    assert new and len(other.presets)==309 and other.find(8,0)
    copy = dest/'受保护的原始数据.sf2'
    copy.write_bytes(b'not a soundfont')
    short = dest/'残缺.sf3'
    with FONT3.open('rb') as f:
        short.write_bytes(f.read(900))
    fake = dest/'损坏.sf2'
    fake.write_bytes(b'RIFF'+(200).to_bytes(4,'little')+b'sfbk'+b'\0'*196)
    for f in (copy,short,fake,dest/'missing.sf2',dest/'bad.dll',dest/'bad.sfz'):
        reject(lambda:lib.add(f))
    event=Event()
    event.set()
    reject(lambda:lib.add(FONT2,event),InterruptedError)
    def cancel_probe(path, stop):
        stop.set()
        raise InterruptedError('cancel')
    with patch('soundfonts._probe',cancel_probe):
        altered=dest/'cancelled.sf2'
        data2=FONT2.read_bytes().replace(b'TimGM6mb',b'TimGM6x1',1)
        assert sha256(data2).hexdigest()!=bank.digest
        altered.write_bytes(data2)
        event.clear()
        reject(lambda:lib.add(altered,event),InterruptedError)
        assert event.is_set() and not (lib.root/(fingerprint(altered)+'.sf2')).exists()
    assert not list(lib.root.glob('.import-*')) and len(lib.all())==3
    assert lib.known('../我的钢琴/受保护的原始数据') is None
    for value in (None,1,[],{},dict(source=[],bank='0',program=25),
                  dict(source=bank.digest,bank=1,program=128),dict(source='no-such-file')):
        assert lib.restore(value)==(BASIC,BASIC.presets[0])
    reject(lambda:lib.remove(BASIC))
    reject(lambda:Piano(Voice(bank.path,bank.digest,149,3)))
    assert len(lib.all())==3
    print('PASS native probe, Chinese paths, SF2 / SF3, 136 + 309 presets, duplicates, malformed, cancelled and missing inputs')
    return bank,other


def render(piano, frames):
    import numpy as np
    samples = (ctypes.c_short*(frames*2))()
    assert piano.lib.fluid_synth_write_s16(piano.synth,frames,samples,0,2,samples,1,2)==0
    return np.ctypeslib.as_array(samples).copy()


def check_synth(sf2, sf3, demo):
    import numpy as np
    from soundfonts import BASIC
    from pianoplayer import Piano
    from ui.sounds import SoundDialog
    banks = [(BASIC,p) for p in BASIC.presets] + [(sf2,sf2.find(0,1)),(sf3,sf3.find(8,0))]
    signatures=[]
    pieces=[]
    peaks=[]
    for i,(bank,preset) in enumerate(banks):
        pi=Piano(bank.choose(preset))
        try:
            pcm=[]
            for ms, keys, velocity in SoundDialog.PHRASE:
                for key in keys:pi.press(1,key,velocity)
                pcm.append(render(pi,ms*48))
                for key in keys:pi.lift(1,key)
            pcm.append(render(pi,24000))
            y=np.concatenate(pcm)
            peak=int(np.max(np.abs(y.astype(int))))
            assert 150<peak<32767,(preset,peak)
            peaks.append(peak)
            signatures.append(sha256(y.tobytes()).hexdigest())
            if i in (0,1,2,6,9):
                pieces.extend((y,np.zeros(2*7200,dtype=np.int16)))
            pi.silence(1)
            if bank.path:
                for ch in (0,1):
                    levels=[]
                    for key in range(128):
                        pi.silence(ch)
                        render(pi,512)
                        pi.press(ch,key,83)
                        levels.append(int(np.max(np.abs(render(pi,8192).astype(int)))))
                        pi.lift(ch,key)
                    assert min(levels)>15,[(k,x) for k,x in enumerate(levels) if x<=15]
        finally:pi.close()
    assert len(set(signatures[:10]))==10
    assert signatures[-1]==signatures[1],'SF3 bank 8 did not select the mellow preset'
    if demo:
        demo.parent.mkdir(parents=True,exist_ok=True)
        with wave.open(str(demo),'wb') as stream:
            stream.setparams((2,2,48000,0,'NONE','not compressed'))
            stream.writeframes(np.concatenate(pieces).tobytes())
    print('PASS 9 built-in voices, SF2 and non-zero-bank SF3, note and score channels on 128 keys, stereo peaks',peaks)


def desktop(app,data,font2,font3,screens):
    from engine import fingerprint
    from ui.main import Window
    from ui.sounds import SoundDialog
    from ui.common import QApplication, QMessageBox, Qt, QTimer
    from PySide6.QtCore import QMimeData,QPoint,QPointF,QUrl
    from PySide6.QtGui import QDragEnterEvent,QDropEvent
    from soundfonts import BASIC,Library
    from piano_capture import capture
    failures=[]
    def hook(*args):
        failures.append(args[1])
        traceback.print_exception(*args)
        modal=app.activeModalWidget()
        if modal:modal.reject()
    sys.excepthook=hook
    def pump(seconds=.05):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            app.processEvents()
            if failures:raise failures[0]
            box=QApplication.activeModalWidget()
            if isinstance(box,QMessageBox):raise AssertionError(box.text())
            time.sleep(.003)
    def until(fn,seconds=25):
        end=time.monotonic()+seconds
        while not fn():
            pump(.015)
            if time.monotonic()>end:raise TimeoutError('waiting for audio or UI')
    def shot(widget,stem):
        if screens:
            screens.mkdir(exist_ok=True,parents=True)
            pump(.1)
            assert widget.grab().save(str(screens/(stem+'.png')))
    def drop(target,files):
        data=QMimeData()
        data.setUrls([QUrl.fromLocalFile(str(f)) for f in files])
        enter=QDragEnterEvent(QPoint(20,18),Qt.CopyAction,data,Qt.LeftButton,Qt.NoModifier)
        app.sendEvent(target,enter)
        assert enter.isAccepted()
        event=QDropEvent(QPointF(20,18),Qt.CopyAction,data,Qt.LeftButton,Qt.NoModifier)
        app.sendEvent(target,event)
        assert event.isAccepted()
    def modal(trigger,fn):
        called=[]
        def perform():
            win=app.activeModalWidget()
            try:
                assert isinstance(win,SoundDialog),win
                fn(win)
                called.append(1)
            finally:
                if win and win.isVisible():win.reject()
        QTimer.singleShot(75,perform)
        trigger()
        pump()
        assert called
    track=data/'test-score'
    from test_piano import exercise
    shutil.copytree(exercise(data),track)
    original=fingerprint(track/'score.musicxml')
    window=Window(data=data)
    window.resize(1240,768)
    tr=window.transport
    window.show()
    pump()
    assert tr.source==BASIC
    def basic(dlg):
        assert dlg.source==BASIC and not dlg.remove.isEnabled()
        assert dlg.table.visualRect(dlg.presets.index(8,0)).bottom()<dlg.table.viewport().height()
        shot(dlg,'sound-library')
        dlg.search.setText('找不到此音色')
        assert not dlg.apply.isEnabled() and not dlg.test.isEnabled()
        dlg.search.setText('柔和')
        assert dlg.selected()==BASIC.find(8,0)
        dlg.test.click()
        until(lambda:dlg.job is None)
        assert dlg.timer.isActive()
        dlg.test.click()
        assert not dlg.timer.isActive()
        assert dlg.candidate.voice.bank==8
        dlg.reject()
    def custom(dlg):
        until(lambda:dlg.job is None)
        assert '已在音源库' in dlg.notice.full
        assert dlg.source.digest==font2.digest
        dlg.search.setText('Piano')
        assert len(dlg.presets.rows)==5
        dlg.table.selectRow(1)
        shot(dlg,'sound-search')
        dlg.test.click()
        until(lambda:dlg.job is None)
        assert dlg.timer.isActive()
        until(lambda:not dlg.timer.isActive())
        assert dlg.candidate.voice==font2.choose(font2.find(0,1))
        dlg.apply.click()
    with capture() as events:
        try:
            modal(window.menus.sounds.trigger,basic)
            assert tr.source==BASIC and tr.preset==BASIC.presets[0]
            modal(lambda:drop(window,[FONT2]),custom)
            assert tr.source==font2 and tr.preset==font2.find(0,1)
            assert not window.jobs.tasks
            until(lambda:tr.player.voice==tr.voice)
            assert [e[2] for e in events[-9:]]==[48,55,60,64,67,48,55,64,72]
            assert all(e[0]==tr.voice and e[1]==1 and e[4]==0 and any(e[5]) for e in events[-9:])
            window.open_score(track)
            pump()
            if not tr.keyboard_toggle.isChecked():tr.keyboard_toggle.click()
            assert tr.page.piano.sound.isVisible() and 'Piano 2' in tr.page.piano.sound.text()
            events.clear()
            tr.preview_note(next(iter(tr.line.velocities)))
            until(lambda:len(events)>0)
            assert events[0][0]==tr.voice and events[0][1]==1
            tr.seek(2.3)
            tr.start()
            until(lambda:tr.run.origin is not None and tr.run.position()>2.6)
            assert any(e[0]==tr.voice and e[1]==0 for e in events)
            marker=[]
            def switch(dlg):
                assert not tr.run
                marker.append(tr.position)
                dlg.resize(650,425)
                dlg.sources.setCurrentRow(dlg.banks.index(font3))
                dlg.search.setText('grand')
                dlg.table.selectRow(dlg.presets.rows.index(font3.find(8,0)))
                shot(dlg,'sound-compact')
                dlg.apply.click()
                until(lambda:dlg.job is None)
            window.set_theme('dark')
            modal(window.detail.piano.sound.click,switch)
            assert tr.run and tr.run.offset==marker[0] and abs(tr.run.speed-tr.rate)<1e-6
            assert tr.preset==font3.find(8,0)
            until(lambda:tr.player.voice==tr.voice and events[-1][0]==tr.voice)
            window.show_review()
            pump()
            assert tr.page is window.review_page and tr.run
            assert tr.preset.name in tr.page.piano.sound.text()
            tr.pause()
            assert tr.page.piano.sound.isVisible()
            shot(window,'sound-editor')
            position=tr.position
            modal(tr.page.piano.sound.click,lambda dlg:dlg.reject())
            assert not tr.run and position==tr.position
            for size in ((920,590),(1060,665),(1440,900)):
                window.resize(*size)
                pump()
                assert window.width()==size[0] and window.height()==size[1]
                dock=window.review_page.piano
                assert dock.sound.geometry().right()<dock.width() and dock.hint.width()>0
            print('PASS choose / preview / cancel, native drop, per-note sound, playback resume, editor, compact, dark and light')
        finally:
            window.close()
            pump()

    def fresh():
        w=Window(data=data)
        w.show()
        pump()
        return w,w.transport
    with capture() as recorded:
        w,tr=fresh()
        try:
            assert tr.source==font3 and tr.preset==font3.find(8,0)
            w.open_score(track)
            until(lambda:tr.line is not None)
            tr.player.preview([60])
            until(lambda:len(recorded)>0)
            assert recorded[-1][0]==tr.voice and any(recorded[-1][-1])
            def remove(dlg):
                dlg.sources.setCurrentRow(dlg.banks.index(font2))
                assert dlg.selected()==font2.find(0,1),'last used preset was not remembered'
                dlg.sources.setCurrentRow(dlg.banks.index(font3))
                assert dlg.selected()==font3.find(8,0)
                with patch('ui.sounds.question',lambda *args:False):
                    dlg.remove.click()
                    assert font3.path.is_file()
                with patch('ui.sounds.question',lambda *args:True):
                    dlg.remove.click()
                    until(lambda:dlg.job is None)
                assert not font3.path.exists() and FONT3.exists()
                assert font3.digest not in tr.last_presets
                assert tr.voice==BASIC.choose(BASIC.presets[0])
                assert dlg.source==BASIC and not dlg.remove.isEnabled()
                bad=data/'wrong.sf2'
                bad.write_bytes(b'not a bank')
                drop(dlg,[bad])
                until(lambda:dlg.job is None)
                assert '未导入' in dlg.notice.full and len(dlg.banks)==2
                drop(dlg,[FONT2])
                until(lambda:dlg.job is None)
                assert dlg.source==font2 and '已在音源库' in dlg.notice.full
                dlg.table.selectRow(2)
                dlg.restore.click()
                assert dlg.selected()==BASIC.presets[0]
                dlg.sources.setCurrentRow(dlg.banks.index(font2))
                dlg.apply.click()
                until(lambda:dlg.job is None)
            modal(tr.open_sounds,remove)
            assert tr.source==font2
            until(lambda:tr.player.voice==tr.voice)
            print('PASS persisted non-zero bank, active-source removal/cancel, safe fallback, dialog drag and drop')
        finally:w.close()
        managed=font2.path
        managed.write_bytes(b'changed after import')
        recorded.clear()
        w,tr=fresh()
        try:
            assert tr.source==font2
            w.open_score(track)
            tr.player.preview([60])
            until(lambda:tr.source==BASIC and len(recorded)>0)
            assert recorded[-1][0]==tr.voice and any(recorded[-1][-1])
            assert '切回' in w.statusBar().currentMessage()
            def recover(dlg):
                dlg.sources.setCurrentRow(1)
                dlg.test.click()
                until(lambda:dlg.job is None)
                assert '重新导入' in dlg.notice.full and not dlg.candidate
                with patch('ui.sounds.QFileDialog.getOpenFileNames',return_value=([str(FONT2)],'')):
                    dlg.add.click()
                until(lambda:dlg.job is None)
                assert fingerprint(managed)==font2.digest and len(dlg.banks)==2
                dlg.apply.click()
                until(lambda:dlg.job is None)
            modal(tr.open_sounds,recover)
            assert tr.source.digest==font2.digest
            assert tr.player.voice in (tr.voice,BASIC.choose(BASIC.presets[0]))
        finally:w.close()
        managed.unlink()
        recorded.clear()
        w,tr=fresh()
        try:
            w.open_score(track)
            tr.player.preview([64])
            until(lambda:tr.source==BASIC and len(recorded)>0)
            assert recorded[-1][0]==tr.voice
            def cancel(dlg):
                dlg.import_files([FONT3])
                dlg.reject()
                until(lambda:not dlg.isVisible())
            modal(tr.open_sounds,cancel)
            assert tr.source==BASIC
            assert not list(tr.library.root.glob('.import-*'))
        finally:w.close()
    assert fingerprint(track/'score.musicxml')==original
    print('PASS corrupt and missing copies, automatic switch to default, repair, cancel, original score unchanged')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--app',type=Path,default=ROOT)
    p.add_argument('--screens',type=Path)
    p.add_argument('--demo',type=Path)
    p.add_argument('--ui-only',action='store_true')
    opts=p.parse_args()
    if opts.screens:opts.screens=opts.screens.resolve()
    if opts.demo:opts.demo=opts.demo.resolve()
    target=opts.app.resolve()
    os.chdir(target)
    sys.path.insert(0,str(target/'app'))
    sys.path.insert(1,str(Path(__file__).resolve().parent))
    with TemporaryDirectory(prefix='font-test-',dir=ROOT/'.build') as temp:
        data=Path(temp)
        os.environ.update(PIANOSCORE_DATA=str(data),QT_QPA_PLATFORM='offscreen')
        from engine import fingerprint
        protected=[fingerprint(p) for p in (FONT2,FONT3)]
        s2,s3=files(data)
        if not opts.ui_only:check_synth(s2,s3,opts.demo)
        from ui.common import setup_app
        desktop(setup_app(),data,s2,s3,opts.screens)
        assert [fingerprint(p) for p in (FONT2,FONT3)]==protected
    print('PASS')
