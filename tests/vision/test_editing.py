"""Offline editing, rendering, recovery and export checks on disposable scores."""
import argparse
from collections import Counter
from pathlib import Path
import json
import os
import shutil
import sys
import time
import traceback
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

ROOT=Path(__file__).resolve().parents[2]


def check_backend(root,temp,midi,video):
    from engine import fingerprint
    from scoreedit import Score,scan
    from ui.livescore import System,toolkit
    import audition
    import wave
    from io import BytesIO
    # An isolated single-voice edit: shrink, insert, delete, extend, undo,
    # and refuse to lengthen through the next sounding note.
    copy=temp/'model'
    shutil.copytree(midi,copy)
    doc=Score(copy)
    assert not doc.has_video and doc.notes[0].midi==72
    other=Score(copy)
    before=doc.spans[:]
    doc.set_pitch(0,73)
    assert doc.view_measure(0).findtext('note/accidental')=='sharp'
    try:
        other.set_pitch(0,74)
        raise AssertionError('stale instance overwrote another writer')
    except ValueError:pass
    assert other.notes[0].midi==72 and not other.undo
    doc.duration(0,'eighth')
    rest=doc.by_bar[0][1]
    assert rest.rest and rest.length==doc.notes[0].length==12
    doc.set_pitch(rest.uid,66)
    doc.set_finger(rest.uid,'L2')
    second=doc.insert(rest.uid,70)
    assert (doc.notes[second].start,doc.notes[second].length)==(12,12)
    doc.delete(rest.uid)
    assert doc.notes[second].anchor==second and not doc.label(rest.uid)
    doc.travel()
    assert doc.label(rest.uid)=='L2' and doc.notes[second].anchor==rest.uid
    doc.travel(True)
    blank=doc.delete(second)
    assert doc.notes[blank].rest
    doc.duration(0,'quarter')
    assert doc.notes[0].length==24 and doc.by_bar[0][1].uid==1
    old=doc.saved
    for op in [lambda:doc.set_pitch(0,109),lambda:doc.duration(0,'half'),
               lambda:doc.insert(0,73),lambda:doc.set_finger(0,'L7')]:
        try:
            op()
            raise AssertionError('invalid edit accepted')
        except ValueError:pass
        assert doc.saved==old
    with patch('scoreedit._write',side_effect=OSError('disk unavailable')):
        try:
            doc.set_pitch(0,76)
            raise AssertionError('should have failed to save')
        except OSError:pass
        assert doc.notes[0].midi==73 and doc.saved==old
    doc.travel()
    assert doc.redo
    doc.set_finger(0,'R3')
    assert not doc.redo
    restored=Score(copy)
    assert restored.notes[0].midi==73 and restored.label(0)=='R3'
    assert restored.spans==before
    for i,m in enumerate(restored.bars):assert scan(m,i)[1]==before[i]
    expected=restored.write(temp/'saved.musicxml')
    assert expected==1 and '_shipu' not in (temp/'saved.musicxml').read_text(encoding='utf8')
    with wave.open(BytesIO(audition.sound_bytes(audition.events(restored,0))),'rb') as wav:
        assert wav.getnframes()>22050 and wav.getframerate()==44100
        assert len(set(wav.readframes(44100)))>20
    # Real pitch continuations must be edited as one. Check original
    # identities cannot accidentally transfer a decision to a replacement.
    chain=temp/'linked'
    shutil.copytree(video,chain)
    (chain/'vision/decisions.json').write_text('{"labels":{},"changes":[]}',encoding='utf8')
    d=Score(chain)
    uid=next(n.uid for n in d.notes.values() if n.tied_out and not n.tied_in)
    linked=d._linked(d.notes[uid])
    pitch=next(k for k in (linked[0].midi+1,linked[0].midi-1,linked[0].midi+2)
               if all(k not in [q.midi for q in d.groups[n.anchor]] for n in linked))
    d.set_pitch(linked[-1].uid,pitch)
    assert all(d.notes[item.uid].midi==pitch for item in linked)
    d.delete(uid)
    assert all(item.uid not in d.notes for item in linked)
    d.travel()
    assert d.notes[uid].midi==pitch
    d.travel()
    assert d.notes[uid].midi==linked[0].midi
    first=next(u for u,row in d.rows_by_id.items() if row.get('finger'))
    d.set_finger(first,'R2')
    d.delete(first)
    assert d.choice(first) is None
    d.travel()
    assert d.choice(first)=='R2'
    proof=fingerprint(chain/'score.musicxml')
    with (chain/'score.musicxml').open('ab') as file:file.write(b'\n')
    assert fingerprint(chain/'score.musicxml')!=proof
    try:
        d.write(temp/'changed.musicxml')
        raise AssertionError('stale export')
    except ValueError:pass
    assert not (temp/'changed.musicxml').exists()
    moved=temp/'voice'
    shutil.copytree(midi,moved)
    d=Score(moved)
    d.move(1,2,'6')
    d.move(2,2,'6')
    assert d.notes[1].staff==2 and d.notes[1].start==24 and d.notes[2].start==48
    assert d.notes[1].midi==76 and d.notes[2].midi==79
    d.travel()
    assert d.notes[1].staff==2 and d.notes[2].staff==1
    print('PASS: rhythm conservation, rest fill, chord promotion, tied notes, undo/redo, '
          'stale writers, failed writes, draft restore, synthesis and immutable sources',flush=True)
    tk=toolkit()
    counts=Counter()
    seen=set()
    for src in sorted((root/'output').glob('*/*/score.musicxml')):
        if not (src.parent/'run.json').exists() or not (src.parent/'score.pdf').is_file():continue
        if not (src.parent/'performance.mid').exists():continue
        digest=fingerprint(src)
        if digest in seen:continue
        seen.add(digest)
        d=Score(src.parent)
        for j in range(0,len(d.bars),3):
            end=min(len(d.bars),j+3)
            sheet=System(tk,d.excerpt(j,end))
            for bar in d.by_bar[j:end]:
                for n in bar:
                    if not n.visible:continue
                    assert n.uid in sheet.hits,(src,n.bar,n.name,n.uid)
                    pt=sheet.hits[n.uid]
                    assert sheet.box.contains(pt),(src,n.uid,pt,sheet.box)
                    counts['rests' if n.rest else 'notes']+=1
        assert digest==fingerprint(src)
    print('PASS: SVG targets on',len(seen),'distinct scores',dict(counts),flush=True)


def check_widgets(temp,screens,midi,video,local_video,app):
    from ui.main import Window
    from ui.chrome import Menus,DocumentBar
    from engine import fingerprint
    from scoreedit import Score
    from PySide6.QtGui import QMouseEvent,QKeyEvent
    from PySide6.QtCore import Qt,QPointF,QEvent
    from PySide6.QtWidgets import QMessageBox
    from ui.sheet import ScoreIndex
    import mido
    errors=[]
    def hook(*args):
        traceback.print_exception(*args)
        errors.append(args[1])
    sys.excepthook=hook
    def pump(t=.05):
        deadline=time.monotonic()+t
        while time.monotonic()<deadline:
            app.processEvents()
            if errors:raise errors[0]
            if isinstance(app.activeModalWidget(),QMessageBox):
                raise AssertionError(app.activeModalWidget().text())
            time.sleep(.005)
    def wait_until(ok,secs=30):
        deadline=time.monotonic()+secs
        while not ok():
            assert time.monotonic()<deadline,'time limit'
            pump()
        pump(.06)
    def mouse(w,ty,pt,buttons=Qt.LeftButton):
        button=Qt.NoButton if ty==QEvent.MouseMove else Qt.LeftButton
        event=QMouseEvent(ty,pt,pt,button,buttons,Qt.NoModifier)
        app.sendEvent(w,event)
        pump(.02)
    def click(w,pt):
        mouse(w,QEvent.MouseButtonPress,pt)
        mouse(w,QEvent.MouseButtonRelease,pt,Qt.NoButton)
    def key(w,code,mod=Qt.NoModifier):
        for ty in (QEvent.KeyPress,QEvent.KeyRelease):
            app.sendEvent(w,QKeyEvent(ty,code,mod))
        pump()
    def shot(name):
        pump(.16)
        if screens:
            screens.mkdir(parents=True,exist_ok=True)
            assert window.grab().save(str(screens/(name+'.png')))
    out=temp/'output/copies'
    folder=out/'midi'
    shutil.copytree(midi,folder)
    protected={p:fingerprint(p) for p in folder.glob('*') if p.is_file()}
    window=Window(data=temp)
    window.resize(1440,900)
    window.show()
    window.open_score(folder)
    pump(.25)
    d=window.detail
    assert d.review.isVisible()
    index=ScoreIndex(d.pages.doc,d.stem.with_suffix('.musicxml'))
    index.load_page(0)
    bar,initial,point=index.positions[0]
    w,h=index.pages[bar.page]
    pt=QPointF(d.pages.pic.width()*point[0]/w,d.pages.pic.height()*point[1]/h)
    mouse(d.pages.pic,QEvent.MouseButtonDblClick,pt)
    pump(.17)
    page=window.review_page
    assert page is not None and page.note.uid==0 and window.stack.currentWidget() is page
    assert page.window()==window and not page.isWindow() and app.activeModalWidget() is None
    assert len(window.findChildren(Menus))==1 and len(window.findChildren(DocumentBar))==1
    assert not page.media.isVisible() and page.sheet.positions and initial==72
    old=page.sheet.positions[0]
    pt=old-QPointF(0,2*page.sheet.steps[0])
    mouse(page.sheet,QEvent.MouseButtonPress,old)
    mouse(page.sheet,QEvent.MouseMove,pt)
    assert page.sheet.ghost is not None
    mouse(page.sheet,QEvent.MouseButtonRelease,pt,Qt.NoButton)
    assert page.note.midi==76 and len(page.model.undo)==1
    assert page.sheet.positions[0]!=old
    key(page.sheet,Qt.Key_Z,Qt.ControlModifier)
    assert page.note.midi==72 and page.redo_btn.isEnabled()
    key(page.sheet,Qt.Key_Y,Qt.ControlModifier)
    assert page.note.midi==76
    key(page.sheet,Qt.Key_Down)
    assert page.note.midi==75 and page.keymap.note==75
    def piano(tone):
        pos=next(rect.center() for k,rect in page.keymap.regions if k==tone)
        if tone%12 in (0,2,4,5,7,9,11):
            pos.setY(page.keymap.height()*.85)
        click(page.keymap,pos+QPointF(1,1))
    piano(73)
    assert page.note.midi==73 and page.caption.text()=='C♯5'
    assert page.model.view_measure(0).findtext('note/accidental')=='sharp'
    page.chord.click()
    piano(77)
    assert page.note.midi==77 and len(page.model.groups[0])==2
    page.chord.click()
    key(page.sheet,Qt.Key_Delete)
    assert page.note.uid==0 and len(page.model.groups[0])==1
    page.length.setCurrentIndex(page.length.findData('eighth'))
    page.length.activated.emit(page.length.currentIndex())
    pump()
    assert page.note.length==12
    page.dotted.click()
    pump()
    assert page.note.length==18
    page.dotted.click()
    pump()
    rest=page.model.by_bar[0][1]
    assert rest.rest and rest.uid in page.sheet.positions
    click(page.sheet,page.sheet.positions[rest.uid])
    assert page.note.uid==rest.uid and not page.delete_btn.isEnabled()
    piano(74)
    assert page.note.midi==74 and page.model.by_bar[0][2].start==24
    page.finger_link.click()
    page.fingers['R2'].click()
    pump()
    assert page.model.label(rest.uid)=='R2' and page.fingers['R2'].isChecked()
    page.note_tab.click()
    player=window.transport
    assert player.line.pitches[rest.uid]==74 and player.line.duration>30
    player.play.click()
    wait_until(lambda:player.run is not None and player.run.origin is not None)
    player.play.click()
    assert player.run is None
    shot('midi-edit')
    window.bar.tabs[1].click()
    assert window.stack.currentWidget() is d and d.stem==folder/'score'
    window.bar.tabs[2].click()
    assert window.review_page is page and page.note.uid==rest.uid and page.model.label(rest.uid)=='R2'
    page.confirm.click()
    assert page.busy_export and not page.confirm.isEnabled()
    wait_until(lambda:not page.busy_export,90)
    assert window.stack.currentWidget() is d and d.stem.parent.parent==folder/'revisions'
    assert d.versions.currentText().startswith('修订版')
    dest=d.stem.parent
    assert all((dest/('score.'+ext)).stat().st_size>100 for ext in ('musicxml','mscz','pdf','mid'))
    xml=ET.parse(dest/'score.musicxml')
    first=xml.findall('./part/measure/note')[:3]
    assert [n.findtext('duration') for n in first]==['12','12','24']
    assert first[1].findtext('.//fingering')=='2'
    with zipfile.ZipFile(dest/'score.mscz') as z:
        doc=ET.fromstring(z.read(next(k for k in z.namelist() if k.endswith('.mscx'))))
        assert doc.findtext('.//Fingering/text')=='2'
        assert doc.findtext('.//Note/pitch')=='73'
    revised=mido.MidiFile(str(dest/'score.mid'))
    starts=[(msg.note,msg.velocity) for track in revised.tracks for msg in track if msg.type=='note_on' and msg.velocity]
    assert len(starts)==182 and (73 in [n for n,v in starts]) and (74 in [n for n,v in starts])
    assert all(fingerprint(path)==digest for path,digest in protected.items())
    shot('revision')
    # Check version-to-working-copy ID conversion for the new second note.
    idx=ScoreIndex(d.pages.doc,d.stem.with_suffix('.musicxml'))
    idx.load_page(0)
    pos=idx.positions[1][2]
    w,h=idx.pages[0]
    d.edit_at(pos[0]/w,pos[1]/h)
    pump()
    assert page.note.uid==rest.uid and page.model.label(rest.uid)=='R2'
    print('PASS: PDF double click, one window, drag, keyboard, piano, duration, chords, '
          'audition, all four real exports and revision-to-draft navigation',flush=True)
    # A full-size video task, including prior decisions, differences and
    # small windows. All writes below belong to a disposable copy.
    dest=out/'video'
    shutil.copytree(video,dest)
    (dest/'vision/decisions.json').write_text('{"labels":{},"changes":[]}',encoding='utf8')
    window.open_score(dest)
    window.bar.tabs[2].click()
    pump(.2)
    page=window.review_page
    assert not page.available and page.note.uid in page.sheet.positions
    assert page.table.viewport().rect().contains(page.table.visualRect(page.table.currentIndex()))
    assert page.sheet.positions and page.note.name=='A3'
    page.shifts[1].click()
    assert page.note.name=='A♭3'
    page.voice.setCurrentIndex(2)
    page.voice.activated.emit(2)
    pump()
    assert page.note.staff==2 and page.note.voice=='5' and page.note.name=='A♭3'
    page.revert_btn.click()
    assert page.note.staff==1 and page.note.name=='A♭3'
    page.finger_link.click()
    page.fingers['R2'].click()
    page.note_tab.click()
    assert page.note.name=='A♭3' and page.model.label(page.note.uid)=='R2'
    initial=page.note.uid
    window.set_theme('light')
    shot('light-editor')
    window.set_theme('dark')
    shot('dark-editor')
    assert page.note.uid==initial
    page.diff_tab.click()
    assert page.diff and page.rows
    row=next(i for i,r in enumerate(page.rows) if r.get('score') and r['kind']=='audio_only')
    page.table.selectRow(row)
    page.correct.click()
    assert len(page.model.state['changes'])==1
    page.revert_btn.click()
    assert page.diff and not page.model.state['changes']
    page.redo_btn.click()
    assert len(page.model.state['changes'])==1
    uid=page.note.uid
    page.apply_diff.click()
    assert page.editing and uid not in page.model.notes
    page.revert_btn.click()
    assert uid in page.model.notes and page.model.label(initial)=='R2'
    page.diff_tab.click()
    row=next(i for i,r in enumerate(page.rows) if r['kind']=='visual_only')
    page.table.selectRow(row)
    add=page.current['midi']
    page.apply_diff.click()
    pump(.1)
    assert page.place_pitch==add
    target=next(u for u in page.sheet.positions if not page.model.notes[u].rest and
                add not in [q.midi for q in page.model.groups[page.model.notes[u].anchor]])
    click(page.sheet,page.sheet.positions[target])
    assert page.note.midi==add and page.place_pitch is None
    page.revert_btn.click()
    for width,height in [(920,590),(1130,700),(1440,900)]:
        window.resize(width,height)
        pump(.18)
        assert page.table.horizontalScrollBar().maximum()==0
        assert page.sheet.positions
        assert page.keymap.height()>=48
        assert page.right.width()>=246 and page.right_toggle.geometry().right()<window.width()
        assert page.scroll.horizontalScrollBar().maximum()==0
    window.open_score(folder)
    assert not window.review_page
    window.show_review()
    pump()
    assert window.review_page.model.label(rest.uid)=='R2'
    assert window.review_page.model.notes[rest.uid].midi==74
    print('PASS: two themes, three viewport sizes, linked MIDI decisions, placing missing notes '
          'and switching between projects',flush=True)
    if local_video:
        filmed=out/'filmed'
        shutil.copytree(local_video,filmed)
        window.open_score(filmed)
        window.show_review()
        page=window.review_page
        wait_until(lambda:page.pix is not None)
        assert page.sheet.isVisible() and page.player.isVisible()
        assert page.audio.isEnabled()
        with patch('winsound.PlaySound') as heard:
            page.audio.click()
            wait_until(lambda:page.audio_job is None)
            assert heard.call_count==1 and heard.call_args.args[0].startswith(b'RIFF')
        page.finger_tab.click()
        wait_until(lambda:page.pix is not None)
        for keep in ('light','dark'):
            window.set_theme(keep)
            shot(keep+'-video')
        page.step_next.click()
        window.show_score()
        wait_until(lambda:page.worker is None)
        assert not page.pix
        print('PASS: synchronized source frames, original audio extraction and video cleanup',flush=True)
    window.close()
    pump(.1)
    assert window.detail.pages.doc is None
    assert all(fingerprint(path)==digest for path,digest in protected.items())


def run(target,temp,screens,song=None):
    os.environ['PIANOSCORE_DATA']=str(temp)
    os.environ['QT_QPA_PLATFORM']='offscreen'
    sys.path.insert(0,str(target/'app'))
    os.chdir(target)
    from ui.common import setup_app
    app=setup_app()
    midi=song or next((p.parent for p in (ROOT/'output').glob('*/20261222-215020-mid/score.musicxml')),ROOT/'.build/scoreplay/spring')
    video=next(p.parent for p in (ROOT/'output').glob('*/20261223-142042-mkv/score.musicxml'))
    local=next((p.parent for p in (ROOT/'output').glob('*/20261223-113200-mp4/run.json') if
                Path(json.loads((p.parent/'vision/fingering.json').read_text(encoding='utf8'))['video']).is_file()),None)
    check_backend(ROOT,temp,midi,video)
    sys.path.insert(0,str(ROOT/'tests/vision'))
    from piano_capture import capture
    with patch('credentials.read_key',return_value=''),capture():
        check_widgets(temp,screens,midi,video,local,app)


if __name__=='__main__':
    args=argparse.ArgumentParser()
    args.add_argument('--app',type=Path,default=ROOT)
    args.add_argument('--screens',type=Path)
    args.add_argument('--song',type=Path,help='Unedited local exercise with 24 divisions')
    opts=args.parse_args()
    with TemporaryDirectory(dir=ROOT/'.build') as directory:
        run(opts.app.resolve(),Path(directory),opts.screens.resolve() if opts.screens else None,opts.song.resolve() if opts.song else None)
    print('PASS',flush=True)
