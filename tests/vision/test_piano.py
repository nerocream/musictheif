"""Offscreen regression for note attacks, the piano dock and full-score playback."""
from pathlib import Path
import argparse
import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def exercise(temp):
    """Create the test project outside the library, even after a library cleanup."""
    target=Path.cwd()
    base=temp/'exercise'
    subprocess.run([sys.executable,'-E','-s','-B','-X','utf8',target/'app/pipeline.py',
                    ROOT/'tests/春日小练习.mid','-o',base,'--device','cpu',
                    '--no-cloud','--no-fingering','--no-feedback','--no-reuse'],
                   cwd=target,check=True,timeout=240)
    [xml]=base.glob('*/*/score.musicxml')
    return xml.parent


def check_timing():
    from pianoplayer import Timeline
    from scoreedit import Notation
    tree=ET.fromstring("""<score-partwise><part><measure number="0">
      <attributes><divisions>4</divisions><time><beats>2</beats><beat-type>4</beat-type></time></attributes>
      <direction><sound tempo="60" dynamics="100"/></direction>
      <note><pitch><step>A</step><octave>4</octave></pitch><duration>4</duration></note>
      <note dynamics="50"><chord/><pitch><step>C</step><octave>5</octave></pitch><duration>4</duration></note>
      <direction><direction-type><dynamics><p/></dynamics></direction-type><sound tempo="120"/></direction>
      <note><pitch><step>G</step><octave>4</octave></pitch><duration>4</duration><tie type="start"/></note>
      </measure><measure number="1">
      <note><pitch><step>G</step><octave>4</octave></pitch><duration>4</duration><tie type="stop"/></note>
      <note><rest/><duration>4</duration></note>
      </measure></part></score-partwise>""")
    line=Timeline(Notation(tree))
    assert line.bars==[0,1.5] and line.duration==2.5
    assert line.starts[0]==line.starts[1]==0 and line.starts[2]==1 and line.starts[3]==1.5
    assert line.cue(0)==(0,1) and line.cue(1.6)==(3,)
    assert line.frames[0].active=={69:90,72:45} and line.chords[1]=={69:90,72:45}
    assert line.frames[line.frame_index(1.6)].active=={67:57}
    assert 1.5 not in line.times and not line.frames[line.frame_index(2.05)].active
    assert line.location(1)==(0,2) and line.location(1.6)==(1,1)
    print('PASS tempo changes, two-note attacks, tied notes through the barline and the final rest')


def check_synth():
    import numpy as np
    from pianoplayer import Piano
    p=Piano()
    try:
        for n,key in enumerate((69,60,73,48)):
            p.silence(0)
            p.press(0,key,82)
            samples=(ctypes.c_short*48000)()
            assert p.lib.fluid_synth_write_s16(p.synth,24000,samples,0,2,samples,1,2)==0
            p.lift(0,key)
            y=np.ctypeslib.as_array(samples)[::2].astype(float)
            power=np.abs(np.fft.rfft(y))
            fundamental=440*2**((key-69)/12)
            local=power[round(fundamental/2)-1:round(fundamental/2)+2].max()
            assert np.max(np.abs(y))>200 and local>.03*power.max(),(key,local,power.max())
        # Ensure even keys outside the sampled concert-piano range produce PCM.
        p.silence(0)
        peaks=[]
        for key in range(128):
            p.silence(1)
            p.lib.fluid_synth_write_s16(p.synth,8192,samples,0,2,samples,1,2)
            p.press(1,key,84)
            assert p.lib.fluid_synth_write_s16(p.synth,8192,samples,0,2,samples,1,2)==0
            peaks.append(int(np.abs(np.ctypeslib.as_array(samples)[:16384]).max()))
            p.lift(1,key)
        assert min(peaks)>45,[(i,x) for i,x in enumerate(peaks) if x<=45]
        print('PASS actual FluidSynth + MS Basic, 48 kHz PCM for all 128 keys and reference frequencies')
    finally:p.close()


class RecordingPiano:
    def __init__(self):
        self.events=[]
        self.keys=[set(),set()]
        self.closed=False

    def connect(self):pass

    def press(self,channel,key,velocity):
        self.keys[channel].add(key)
        self.events.append(('on',channel,key,velocity,time.monotonic()))

    def lift(self,channel,key):
        self.keys[channel].discard(key)
        self.events.append(('off',channel,key,None,time.monotonic()))

    def pedal(self,channel,down):
        self.events.append(('pedal',channel,down,None,time.monotonic()))

    def silence(self,channel):
        self.keys[channel].clear()
        self.events.append(('silence',channel,None,None,time.monotonic()))

    def attacks(self,ch=1,start=0):
        return [e[2] for e in self.events[start:] if e[:2]==('on',ch)]

    def close(self):
        self.closed=True


def check_fast_repeats():
    """Deliberately advance the audio clock across two closely repeated strikes."""
    from threading import Event
    from pianoplayer import NoteSequence, Player
    finished=Event()
    class LateDevice(RecordingPiano):
        now=0.
        def press(self,channel,key,velocity):
            super().press(channel,key,velocity)
            if key==60 and velocity in (62,84):self.now+=.14
            if key==65:finished.set()
    notes=NoteSequence.excerpt([(0.,.065,60,62),(.02,.03,60,73),(.045,.06,60,84),(.11,.19,65,88)])
    for start,expected in [(0.,[(60,62),(60,73),(60,84),(65,88)]),(.092,[(60,84),(65,88)])]:
        device=LateDevice()
        errors=[]
        finished.clear()
        player=Player(errors.append,lambda:device)
        with patch('pianoplayer.monotonic',lambda:device.now):
            try:
                player.play(notes,start)
                assert finished.wait(3) and not errors,errors
                assert [(e[2],e[3]) for e in device.events if e[0]=='on']==expected
            finally:player.close()
    print('PASS delayed audio wake preserves rapid repeated attacks, seek skips prior attacks')


def verify(app,temp,images,soak,long_play=False):
    from ui.main import Window
    from ui.sheet import ScoreIndex
    from ui.piano import RANGES
    from pianoplayer import Timeline
    from engine import fingerprint
    from PySide6.QtCore import QEvent,QPoint,QPointF,Qt,QTimer,QTime
    from PySide6.QtGui import QKeyEvent,QMouseEvent,QWheelEvent
    from PySide6.QtWidgets import QMenu,QSpinBox,QTimeEdit,QMessageBox,QPushButton
    errors=[]
    def hook(*args):
        traceback.print_exception(*args)
        errors.append(args[1])
    sys.excepthook=hook
    def pump(duration=.06):
        end=time.monotonic()+duration
        while time.monotonic()<end:
            app.processEvents()
            if errors:raise errors[0]
            message=window.statusBar().currentMessage()
            if '钢琴播放失败' in message:raise AssertionError(message)
            if isinstance(app.activeModalWidget(),QMessageBox):
                raise AssertionError(app.activeModalWidget().text())
            time.sleep(.003)
    def wait(condition,limit=5):
        deadline=time.monotonic()+limit
        while not condition():
            if time.monotonic()>deadline:raise AssertionError('timeout')
            pump(.025)
    def key(widget,k,mod=Qt.NoModifier):
        for ty in (QEvent.KeyPress,QEvent.KeyRelease):
            app.sendEvent(widget,QKeyEvent(ty,k,mod))
        pump()
    def mouse(widget,pt,ty,mod=Qt.NoModifier):
        btn=Qt.LeftButton if ty!=QEvent.MouseMove else Qt.NoButton
        btns=Qt.NoButton if ty==QEvent.MouseButtonRelease else Qt.LeftButton
        app.sendEvent(widget,QMouseEvent(ty,pt,pt,btn,btns,mod))
        pump(.03)
    def click(widget,pt,mod=Qt.NoModifier):
        mouse(widget,pt,QEvent.MouseButtonPress,mod)
        mouse(widget,pt,QEvent.MouseButtonRelease,mod)
    def play_key(board,k,mod=Qt.NoModifier):
        pt=next(rect.center() for n,rect in board.regions if k==n)
        if k%12 in (0,2,4,5,7,9,11):pt.setY(board.height()*.83)
        pt+=QPointF(1,1)
        assert board.rect().contains(pt.toPoint()) and board.at(pt)==k
        click(board,pt,mod)
    def shot(name):
        pump(.12)
        if images:
            images.mkdir(parents=True,exist_ok=True)
            assert window.grab().save(str(images/(name+'.png')))
    def advancing(run,previous):
        tr.tick()
        assert tr.run is run and tr.timer.isActive() and tr.position>previous
        assert tr.track.value()==round(tr.position*1000)
        bar,beat=tr.line.location(tr.position)
        assert tr.place.text()==f'{bar+1}.{beat}'
        assert tr.page.piano.keys.sounding==set(tr.line.frames[tr.line.frame_index(tr.position)].active)
        return tr.position

    def browse_printed():
        pages=d.pages
        index=d.notation_index()
        boundary=next(i for i,r in enumerate(index.printed) if r.page==1)
        last=len(pages.doc)-1
        assert last>=2
        # Baseline: playback turns the page itself until the reader takes over.
        tr.seek(tr.line.bars[boundary]-.32)
        tr.start()
        wait(lambda:pages.page==1 and pages.render_key[0]==1)
        assert not tr.browsing and not d.follow_button.isVisible() and pages.pic.marker
        tr.seek(tr.line.bars[boundary]-.45)
        wait(lambda:pages.page==0 and tr.run.origin is not None)
        run,where=tr.run,tr.position
        pages.next.click()
        key(window,Qt.Key_PageDown)
        assert pages.page==2
        pages.number.setValue(last+1)
        wait(lambda:pages.marker[0]==1 and pages.render_key[0]==last)
        assert tr.browsing and d.follow_button.isVisible() and not pages.pic.marker
        assert pages.page==last and pages.number.value()==last+1
        where=advancing(run,where)
        shot('browse-reader')
        pages.list.setCurrentRow(0)
        pump(.15)
        assert pages.page==0 and pages.marker[0]==1 and not pages.pic.marker
        d.follow_button.click()
        pump(.14)
        assert not tr.browsing and pages.page==1 and pages.pic.marker
        where=advancing(run,where)
        # Return before the lazy renderer has replaced the previous bitmap.
        pages.back.click()
        d.follow_button.click()
        pump(.1)
        assert pages.page==1 and pages.pic.marker and not pages.reset_scroll
        key(window,Qt.Key_PageUp)
        assert pages.page==0 and tr.browsing
        previous=d.versions.currentIndex()
        if previous>0:
            d.versions.setCurrentIndex(0)
            pump(.1)
            assert pages.page==0 and tr.browsing
            where=advancing(run,where)
            d.versions.setCurrentIndex(previous)
            pump(.1)
            assert pages.page==0 and tr.browsing
            advancing(run,where)
        tr.pause()
        frozen=tr.position
        pages.number.setValue(last+1)
        pump(.12)
        assert tr.position==frozen and pages.page==last and tr.browsing
        tr.start()
        pump(.2)
        assert pages.page==last and tr.position>frozen
        tr.seek(tr.position)
        pump(.15)
        assert not tr.browsing and pages.page==1 and pages.pic.marker
        viewport=pages.scroll.viewport()
        pt=QPointF(viewport.rect().center())
        app.sendEvent(viewport,QWheelEvent(pt,pt,QPoint(),QPoint(0,-240),Qt.NoButton,
                                           Qt.NoModifier,Qt.NoScrollPhase,False))
        offset=pages.scroll.verticalScrollBar().value()
        run,where=tr.run,tr.position
        pump(.35)
        assert tr.browsing and pages.scroll.verticalScrollBar().value()==offset
        assert not d.follow_button.text() and '回到播放位置' in d.follow_button.accessibleName()
        advancing(run,where)
        tr.rewind.click()
        pump(.15)
        assert not tr.browsing and pages.page==0 and tr.position<2
        tr.pause()
        print('PASS manual PDF pages, automatic page boundary, rapid return, versions and pause/resume')

    def browse_editor(pg):
        run,where=tr.run,tr.position
        if not app.activeWindow():window.activateWindow()
        pg.bar_no.setFocus()
        wait(pg.bar_no.hasFocus)
        pg.bar_no.selectAll()
        for digit in '51':
            for typ in (QEvent.KeyPress,QEvent.KeyRelease):
                app.sendEvent(pg.bar_no,QKeyEvent(typ,ord(digit),Qt.NoModifier,digit))
            pump(.35)
        key(pg.bar_no,Qt.Key_Return)
        assert pg.note.bar==50 and pg.bar_no.value()==51 and tr.browsing
        assert f'第 {tr.line.bar_at(tr.position)+1} 小节' in pg.follow_button.text()
        where=advancing(run,where)
        pg.bar_no.setValue(3)
        pump(.2)
        assert tr.browsing and pg.follow_button.isVisible() and pg.note.bar==2
        where=advancing(run,where)
        pt=QPointF(pg.sheet.rect().center())
        step=pg.sheet.measures
        app.sendEvent(pg.sheet,QWheelEvent(pt,pt,QPoint(),QPoint(0,-120),Qt.NoButton,
                                            Qt.NoModifier,Qt.NoScrollPhase,False))
        pump(.4)
        assert pg.note.bar==2+step and pg.bar_no.value()==3+step
        assert pg.sheet.playhead in tr.line.cue(tr.position)
        assert pg.sheet.playhead not in pg.sheet.positions and pg.note.uid in pg.sheet.positions
        shot('browse-editor')
        if not app.activeWindow():window.activateWindow()
        pg.sheet.setFocus()
        wait(pg.sheet.hasFocus)
        key(pg.sheet,Qt.Key_PageUp)
        assert pg.note.bar==2
        where=advancing(run,where)
        pg.follow_button.click()
        pump(.2)
        assert not tr.browsing and pg.note.bar==tr.line.bar_at(tr.position)
        assert pg.sheet.playhead in pg.sheet.positions and pg.sheet.track_playhead
        advancing(run,where)
        pg.jump(2)
        tr.pause()
        frozen=tr.position
        pg.jump(4)
        assert tr.browsing and pg.note.bar==4 and tr.position==frozen
        pg.follow_button.click()
        assert not tr.run and not tr.browsing and tr.position==frozen
        assert pg.note.bar==tr.line.bar_at(frozen)
        tr.start()
        wait(lambda:tr.run.origin is not None)
        run,where=tr.run,tr.position
        pg.jump(2)
        assert tr.browsing
        pg.jump(tr.line.bar_at(tr.position))
        pump(.1)
        assert not tr.browsing and pg.sheet.track_playhead
        advancing(run,where)
        boundary=5
        tr.seek(tr.line.bars[boundary]-.6)
        wait(lambda:tr.run.origin is not None)
        run,where=tr.run,tr.position
        pg.jump(boundary)
        assert tr.browsing
        wait(lambda:tr.line.bar_at(tr.position)==boundary and not tr.browsing)
        assert pg.note.bar==boundary and pg.sheet.track_playhead
        advancing(run,where)
        print('PASS manual editor wheel, bar and PgUp, independent playhead, return playing or paused')
    source=exercise(temp)
    long=next((ROOT/'output').glob('*/20261223-173459-mkv'),None)
    folder=temp/'output'/'copy'/'piano'
    shutil.copytree(source,folder)
    protected=fingerprint(folder/'score.musicxml')
    window=Window(data=temp)
    audio=RecordingPiano()
    tr=window.transport
    tr.player.factory=lambda:audio
    try:
        window.resize(1440,900)
        window.show()
        pump()
        assert not tr.isVisible() and not tr.shortcuts['P'].isEnabled()
        window.open_score(folder)
        d=window.detail
        pump(.29)
        assert tr.isVisible() and tr.line.duration==40. and not d.piano.isVisible()
        assert not audio.attacks()
        key(window,Qt.Key_P)
        assert d.piano.isVisible() and tr.keyboard_toggle.isChecked() and window.menus.keys.isChecked()
        board=d.piano.keys
        assert len(board.regions)==88 and min(p for p,r in board.regions)==21
        play_key(board,60)
        play_key(board,61)
        wait(lambda:not audio.keys[1])
        assert audio.attacks()==[60,61] and not (folder/'editing/decisions.json').exists()
        idx=ScoreIndex(d.pages.doc,d.stem.with_suffix('.musicxml'))
        idx.load_page(0)
        uid=next(u for u in idx.positions if tr.line.starts[u]>7 and tr.line.pitches[u])
        _,midi,(x,y)=idx.positions[uid]
        width,height=idx.pages[0]
        pt=QPointF(x/width*d.pages.pic.width(),y/height*d.pages.pic.height())
        click(d.pages.pic,pt)
        assert audio.attacks()[-1]==midi and d.pages.marker and board.note==midi
        assert tr.position==tr.line.starts[uid]
        key(window,Qt.Key_Space)
        wait(lambda:tr.run is not None and tr.run.origin is not None)
        assert audio.keys[0]
        start=tr.position
        pump(.24)
        key(window,Qt.Key_Space)
        assert not tr.run and tr.position>start+.15
        paused=tr.position
        pump(.25)
        assert tr.position==paused and not audio.keys[0]
        tr.play.click()
        pump(.14)
        assert tr.position>paused
        first=QPointF(tr.track.width()*.27,14.)
        last=QPointF(tr.track.width()*.67,14.)
        mouse(tr.track,first,QEvent.MouseButtonPress)
        assert not tr.run
        mouse(tr.track,last,QEvent.MouseMove)
        mouse(tr.track,last,QEvent.MouseButtonRelease)
        wait(lambda:tr.run is not None and tr.run.origin is not None)
        assert .64<tr.position/tr.line.duration<.71
        tr.set_rate(.5)
        pump(.35)
        assert tr.run and tr.run.speed==.5
        tr.pause()
        tr.set_rate(1.)
        def jump_dialog(by_bar):
            def go():
                menu=app.activePopupWidget()
                try:
                    assert isinstance(menu,QMenu)
                    field=menu.findChild(QSpinBox if by_bar else QTimeEdit)
                    if by_bar:field.setValue(6)
                    else:field.setTime(QTime(0,0,18,125))
                    buttons=menu.findChildren(QPushButton)
                    buttons[1 if by_bar else 0].click()
                finally:
                    if menu:menu.close()
            QTimer.singleShot(80,go)
            (tr.place if by_bar else tr.time).click()
            if not app.activeWindow():window.activateWindow()
            pump()
        jump_dialog(False)
        assert abs(tr.position-18.125)<.001
        jump_dialog(True)
        assert tr.position==tr.line.bars[5]
        tr.rewind.click()
        assert tr.position==0 and tr.track.value()==0
        tr.seek(20.1)
        shot('read-piano')
        assert tr.line.bar_at(tr.position)==8 and d.pages.pic.marker
        print('PASS reader key preview, PDF note, P, Space, resume, drag while playing, rate and rewind')
        window.show_review()
        pump(.23)
        pg=window.review_page
        board=pg.keymap
        assert pg.note.bar==8 and pg.bar_no.value()==9 and board.isVisible()
        tr.start()
        pump(.09)
        uninterrupted=tr.run
        where=tr.position
        window.show_score()
        pump(.08)
        assert tr.run is uninterrupted and tr.position>where
        window.show_review()
        pump(.1)
        assert tr.run is uninterrupted and tr.page is pg and pg.note.bar==tr.line.bar_at(tr.position)
        tr.pause()
        assert not hasattr(pg,'note_sound') and not hasattr(pg,'listen')
        key(pg.sheet,Qt.Key_P)
        assert not board.isVisible() and not window.menus.keys.isChecked()
        window.menus.keys.trigger()
        pump(.18)
        assert board.isVisible() and window.menus.keys.isChecked()
        window.menus.fill_piano()
        assert len(window.menus.piano_settings.menu().actions())>=8
        for place in (pg.table,pg.sheet,pg.bar_no):
            place.setFocus()
            key(app.focusWidget(),Qt.Key_P)
            assert not board.isVisible(),(type(place).__name__,type(app.focusWidget()).__name__)
            key(app.focusWidget(),Qt.Key_P)
            assert board.isVisible(),(type(place).__name__,type(app.focusWidget()).__name__)
        pg.sheet.setFocus()
        pg.jump(0)
        pump(.19)
        assert pg.note.uid==0
        base=len(audio.events)
        click(pg.sheet,pg.sheet.positions[0])
        click(pg.sheet,pg.sheet.positions[0])
        assert audio.attacks(start=base)==[72,72]
        assert not pg.model.modified
        tr.option('preview',False)
        click(pg.sheet,pg.sheet.positions[0])
        assert audio.attacks(start=base)==[72,72]
        tr.option('preview',True)
        pg.piano.preview.click()
        play_key(board,73)
        assert not pg.model.modified and pg.note.midi==72
        assert audio.attacks(start=base)==[72,72,73]
        pg.piano.preview.click()
        play_key(board,73)
        assert pg.note.midi==73 and tr.line.pitches[0]==73
        tr.start()
        pump(.08)
        before_switch=tr.run
        window.show_score()
        pump(.06)
        assert tr.run is not before_switch and tr.run and tr.line.pitches[0]==72
        window.show_review()
        pump(.08)
        assert tr.run and tr.line.pitches[0]==73
        tr.pause()
        pg.jump(0)
        play_key(board,77,Qt.ShiftModifier)
        assert len(pg.model.groups[0])==2 and pg.note.midi==77
        assert audio.attacks(start=base)==[72,72,73,73,77]
        tr.option('whole_chord',True)
        tr.option('dynamics',True)
        tr.option('duration',500)
        click(pg.sheet,pg.sheet.positions[0])
        assert audio.attacks(start=base)[-2:]==[73,77]
        # The fresh exercise retains the original melody's MIDI velocity.
        # The inserted chord tone inherits the score's mp marking.
        heard=[e[3] for e in audio.events if e[:2]==('on',1)][-2:]
        assert heard==[80,70],(heard,tr.line.chords[0])
        before=len(audio.attacks())
        pg.revert_btn.click()
        pump()
        pg.revert_btn.click()
        pump()
        assert pg.note.midi==72 and tr.line.pitches[0]==72 and len(audio.attacks())==before
        pg.length.setCurrentIndex(pg.length.findData('eighth'))
        pg.length.activated.emit(pg.length.currentIndex())
        pump()
        rest=pg.model.by_bar[0][1]
        assert rest.rest
        click(pg.sheet,pg.sheet.positions[rest.uid])
        assert pg.note.rest and len(audio.attacks())==before
        pg.revert_btn.click()
        pump()
        assert tr.line.pitches[0]==72
        index=pg.table.model().index(1,2)
        click(pg.table.viewport(),QPointF(pg.table.visualRect(index).center()))
        assert audio.attacks()[-1]==pg.note.midi and len(audio.attacks())==before+1
        print('PASS repeated notes, rest silence, click vs selection, chord playback, preview only, Shift and undo')
        for width,height in ((920,590),(1110,690),(1440,900)):
            window.resize(width,height)
            pump(.16)
            assert window.width()<=width and board.height()>=48
            assert tr.track.width()>=70 and tr.play.isVisible()
            for count in RANGES:
                tr.option('count',count)
                pump(.03)
                assert len(board.regions)==count
                for n,rect in board.regions:
                    pt=rect.center()
                    if n%12 in (0,2,4,5,7,9,11):pt.setY(board.height()*.85)
                    assert board.at(pt+QPointF(1,1))==n,(count,n)
        tr.option('count',88)
        pt=QPointF(450,30)
        def wheel(delta,mod):
            ev=QWheelEvent(pt,pt,QPoint(),QPoint(0,delta),Qt.NoButton,mod,Qt.NoScrollPhase,False)
            app.sendEvent(board,ev)
            pump()
        wheel(360,Qt.ControlModifier)
        prior=board.pan
        assert board.zoom>1 and pg.piano.reset.isVisible()
        wheel(-120,Qt.NoModifier)
        assert board.pan>prior
        pg.piano.reset.click()
        assert board.zoom==1
        tr.option('labels','all')
        tr.option('count',61)
        pg.piano.preview.click()
        assert pg.piano.preview.isChecked()
        before=pg.model.generation
        play_key(board,60)
        assert pg.model.generation==before
        window.set_theme('dark')
        tr.seek(24.9)
        tr.play.click()
        pump(.34)
        assert tr.run and tr.line.bar_at(tr.position)==10 and pg.sheet.playhead in pg.sheet.positions
        assert pg.note.bar==10 and pg.note.uid==pg.sheet.playhead and pg.bar_no.value()==11
        original=pg.model.generation
        play_key(pg.keymap,71)
        assert pg.model.generation==original and tr.run
        shot('playback-dark')
        key(pg.sheet,Qt.Key_Space)
        assert tr.run is None
        window.set_theme('light')
        tr.seek(39.82)
        tr.play.click()
        pump(.45)
        assert tr.position==40 and not tr.run and not audio.keys[0] and not tr.play.isChecked()
        tr.play.click()
        pump(.13)
        assert tr.run and tr.position<1
        tr.pause()
        print('PASS keyboard sizes, zoom/pan, both themes, bar transitions, correct end and replay')
        if long:
            large=folder.parent/'long'
            shutil.copytree(long,large)
            window.open_score(large)
            pump(.25)
            assert tr.position==0 and not tr.run
            assert len(tr.line.bars)==132 and tr.line.duration>240
            browse_printed()
            tr.seek(tr.line.bars[70]+.05)
            pump(.26)
            assert d.pages.page>0 and d.pages.marker[0]==d.pages.page
            assert d.pages.pic.marker==d.pages.marker[1]
            window.show_review()
            pump(.3)
            pg=window.review_page
            assert pg.note.bar==70 and pg.keymap.count==61
            tr.start()
            pump(.18)
            assert tr.run and tr.run.origin is not None
            shot('playback-light')
            browse_editor(pg)
            tr.seek(tr.line.duration-1.05)
            pump(.26)
            assert tr.run and tr.line.bar_at(tr.position)==131 and pg.sheet.playhead in pg.sheet.positions
            tr.pause()
            assert pg.note.bar==131
            assert tr.position>275
            tr.seek(0.)
            tr.set_rate(2.)
            if long_play:
                mark=len(audio.events)
                start=time.monotonic()
                tr.start()
                bars_seen=set()
                while tr.run:
                    assert time.monotonic()-start<155
                    bars_seen.add(pg.note.bar)
                    pump(.05)
                got=audio.attacks(0,mark)
                expected=sum(len(frame.attacks) for frame in tr.line.frames)
                print('Long playback',len(got),'of',expected,'attacks,',len(bars_seen),'bars,',
                      round(time.monotonic()-start,2),'seconds',flush=True)
                assert len(bars_seen)==len(tr.line.bars) and len(got)==expected
                tr.seek(0.)
            tr.start()
            wait(lambda:bool(audio.keys[0]))
            window.home()
            pump()
            assert not tr.run and not audio.keys[0] and not tr.isVisible()
            assert not tr.shortcuts['P'].isEnabled()
            saved=tr.position
            assert saved>0
            window.open_score(large)
            pump(.18)
            assert not tr.run and tr.position==saved and tr.track.value()==round(saved*1000)
            window.show_review()
            tr.seek(tr.line.bars[72]+.124)
            saved=tr.position
            window.home()
            window.open_score(large)
            pump(.18)
            assert tr.position==saved and not tr.run and tr.line.bar_at(tr.position)==72
            assert d.pages.marker[0]==d.pages.page>0
            window.home()
            print('PASS editor to home, paused and playing, restored on the correct printed page')
            print('PASS 132 bars: PDF auto-scroll, seek into the last bar, pause, shut off on leaving')
        if soak:
            window.open_score(folder)
            pump(.3)
            tr.set_rate(2.)
            tr.seek(0.)
            before=len(audio.events)
            start=time.perf_counter()
            tr.start()
            wait(lambda:not tr.run,28)
            actual=audio.attacks(0,before)
            expected=sum(len(f.attacks) for f in tr.line.frames)
            print('Complete playback',len(actual),'of',expected,'attacks, elapsed',time.perf_counter()-start)
            assert len(actual)==expected and not audio.keys[0]
        assert protected==fingerprint(folder/'score.musicxml')
    finally:
        window.close()
        pump(.04)
    assert audio.closed
    win2=Window(data=temp)
    try:
        assert not win2.transport.saved_positions and not win2.transport.saved_versions
        assert win2.transport.options['duration']==500 and win2.transport.options['count']==61
        assert win2.transport.options['labels']=='all'
        assert win2.transport.options['whole_chord']
        assert win2.transport.options['visible']
        print('PASS persisted keyboard and audition settings, original score hash unchanged')
    finally:win2.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--screens',type=Path)
    parser.add_argument('--soak',action='store_true')
    parser.add_argument('--long-play',action='store_true')
    args=parser.parse_args()
    target=args.app.resolve()
    images=args.screens.resolve() if args.screens else None
    os.environ['QT_QPA_PLATFORM']='offscreen'
    sys.path.insert(0,str(target/'app'))
    with tempfile.TemporaryDirectory(dir=ROOT/'.build') as temp:
        os.environ['PIANOSCORE_DATA']=str(temp)
        os.chdir(target)
        from ui.common import setup_app
        app=setup_app()
        check_timing()
        check_fast_repeats()
        check_synth()
        with patch('credentials.read_key',return_value=''):
            verify(app,Path(temp),images,args.soak,args.long_play)
        print('PASS')
