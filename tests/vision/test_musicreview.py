"""Exercise the native analysis page against isolated project copies and both palettes."""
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

ROOT=Path(__file__).resolve().parents[2]


def run(opts,temp):
    target=opts.app.resolve()
    source=opts.song.resolve()
    if opts.screens:opts.screens=opts.screens.resolve()
    # The x64 launcher sets this before loading Python. Verovio's Windows
    # resource loader expects an ASCII relative path from the program root.
    os.chdir(target)
    sys.path.insert(0,str(target/'app'))
    sys.path.insert(1,str(Path(__file__).resolve().parent))
    from piano_capture import capture
    os.environ.update(PIANOSCORE_DATA=str(temp),QT_QPA_PLATFORM='offscreen')
    from PySide6.QtCore import QTimer,Qt
    from ui.common import setup_app,apply_theme,load_json
    from ui.main import Window
    from ui.library import ImportOptions
    from ui.musicreview import MusicReview,_notes
    from engine import fingerprint
    from audition import sound_bytes
    import mido
    folder=temp/'test-song'
    shutil.copytree(source,folder)
    plan=load_json(folder/'analysis/musical.json')
    protected={p:fingerprint(folder/p) for p in ['score.musicxml','performance.mid','score.mid','score.mscz']}
    app=setup_app()
    failures=[]
    def fail(*args):
        failures.append(args[1])
        traceback.print_exception(*args)
        modal=app.activeModalWidget()
        if modal:modal.reject()
    sys.excepthook=fail
    def pump(fn=lambda:True,limit=35):
        end=time.monotonic()+limit
        while True:
            app.processEvents()
            if failures:raise failures[0]
            if fn():return
            if time.monotonic()>end:raise TimeoutError('Qt task')
            time.sleep(.015)
    def screenshot(w,name):
        if opts.screens:
            opts.screens.mkdir(parents=True,exist_ok=True)
            pump()
            assert w.grab().save(str(opts.screens/(name+'.png')))
    window=Window()
    window.resize(1280,768)
    window.show()
    pump()
    window.open_score(folder)
    pump()
    assert window.detail.inspect.isVisible()
    options=ImportOptions(window)
    assert options.reuse.isChecked()
    assert options.compare.isChecked() and options.feedback.isChecked() and not options.symbols.isChecked()
    options.compare.setChecked(False)
    assert not options.feedback.isEnabled()
    options.reject()
    if (folder/'feedback/result.json').exists():
        from pianoplayer import Timeline
        assert window.detail.feedback_button.isVisible()
        window.detail.versions.setCurrentIndex(0)
        pump()
        original=window.transport.line
        assert original is not None
        window.detail.feedback_button.click()
        pump()
        assert window.detail.stem==window.detail.feedback_stem
        variant=window.transport.line
        check=Timeline.printed(folder/'feedback/score.musicxml')
        assert variant.pitches==check.pitches and variant.velocities==check.velocities
        assert variant.starts==check.starts
        assert original.pitches!=variant.pitches or original.velocities!=variant.velocities
        assert abs(original.duration-variant.duration)<.003 and original.bars==variant.bars
        assert window.detail.rounds.text().count('轮')==len(window.detail.feedback_info['trials'])
        screenshot(window,'feedback-detail')
        print('PASS desktop timeline, pitches and velocities followed the selected edition')
    dlg=MusicReview(window.detail,folder,plan)
    dlg.show()
    pump()
    assert len(dlg.rows)>0
    if dlg.feedback:
        assert dlg.filter.currentData()=='feedback' and dlg.hear_better.isVisible()
        assert len(dlg.rows)==len(dlg.feedback['accepted'])
        assert dlg.table.isColumnHidden(3)
        screenshot(dlg,'feedback')
        with capture() as recorded:
            for selected in (False,True):
                recorded.clear()
                dlg.play(False,selected)
                assert dlg.playing and dlg.preview_run is window.transport.player.request
                pump(lambda:not dlg.playing)
                assert not dlg.preview_run.error
                check_clip(dlg.preview_run,recorded,window.transport.voice)
                assert dlg.variants[selected][dlg.index]
        assert dlg.variants[False]!=dlg.variants[True]
        dlg.filter.setCurrentIndex(dlg.filter.findData(''))
    for theme in ('light','dark'):
        apply_theme(theme)
        dlg.resize(880 if theme=='light' else 746,648 if theme=='light' else 545)
        pump()
        screenshot(dlg,theme+'-analysis')
        assert dlg.jump.isVisible() and dlg.table.isVisible()
        assert dlg.hear_performance.width()>=90
        assert dlg.graph.width()>510
    if len(plan['keys'])>1:
        dlg.section.activated.emit(1)
        assert dlg.index==dlg.key_starts[1]
    dlg.graph.chosen.emit(5)
    assert dlg.index==5
    for mode in (True,False):
        events=_notes(plan,dlg.audio,5,mode)
        assert events and len(sound_bytes(events))>4400
        with capture() as recorded:
            dlg.play(mode)
            assert dlg.playing and dlg.preview_run is window.transport.player.request
            pump(lambda:not dlg.playing)
            assert not dlg.preview_run.error
            check_clip(dlg.preview_run,recorded,window.transport.voice)
    dlg.filter.setCurrentIndex(dlg.filter.findData(''))
    assert len(dlg.rows)==len(plan['issues'])
    for i,item in enumerate(dlg.rows):
        if item.get('related'):
            dlg.table.setCurrentCell(i,2)
            a=dlg.index
            dlg.compare_bar()
            assert dlg.index!=a
            dlg.compare_bar()
            assert dlg.index==a
            break
    candidate=next(i for i,row in enumerate(dlg.rows) if (row.get('edit') or {}).get('kind')=='early_release')
    dlg.table.setCurrentCell(candidate,3)
    dlg.table.item(candidate,3).setCheckState(Qt.Checked)
    assert dlg.selection and dlg.export.isEnabled()
    with patch('ui.musicreview.warning',lambda obj,message:fail(ValueError,ValueError(message),None)):
        dlg.export.click()
        pump(lambda:not dlg.exporting)
    assert dlg.new_midi and dlg.new_midi.is_file()
    old=mido.MidiFile(folder/'performance.mid')
    new=mido.MidiFile(dlg.new_midi)
    assert sum(m.type=='note_on' and m.velocity>0 for m in old)==sum(
        m.type=='note_on' and m.velocity>0 for m in new)
    assert all(fingerprint(folder/name)==h for name,h in protected.items())
    dlg.reject()
    print('PASS: palettes, options, tempo cursor, key segments, synthesized A/B, issue filters, separate revised MIDI')
    def jump():
        dlg=app.activeModalWidget()
        assert isinstance(dlg,MusicReview)
        dlg.locate(7)
        dlg.open_bar()
    QTimer.singleShot(75,jump)
    with patch('ui.main.warning',lambda *args:fail(ValueError,ValueError(str(args[1])),None)):
        window.detail.inspect.click()
        pump(lambda:window.review_page is not None)
    page=window.review_page
    pump(lambda:bool(page.note))
    assert page.note.bar==7
    pump(lambda:bool(page.sheet.systems) or bool(page.sheet.message))
    assert page.sheet.systems and not page.sheet.message,page.sheet.message
    assert any(page.note.uid in system.hits for system in page.sheet.systems)
    context=page.model.contexts[7]
    b=plan['bars'][7]
    assert abs(context.seconds-(b['start_s']-plan['bars'][0]['start_s']))<.002
    screenshot(window,'music-linked-editor')
    if dlg.feedback:
        old_state=page.model.state.copy()
        count,conflicts=page.model.apply_feedback(preview=True)
        assert count
        with patch('ui.detail.question',lambda *a:True),patch('ui.detail.warning',lambda *a:fail(ValueError,ValueError(str(a[1])),None)):
            window.detail.show_feedback()
            pump()
        assert len(page.model.state['measures'])==len(old_state['measures'])+count
        assert all(page.model.state['measures'][k]==v for k,v in old_state['measures'].items())
        assert page.model.state['labels']==old_state['labels']
        page.travel(False)
        pump()
        assert page.model.state==old_state
        page.travel(True)
        pump()
        assert page.model.apply_feedback(preview=True)==(0,conflicts)
        pump(lambda:bool(page.sheet.systems))
        assert any(page.note.uid in system.hits for system in page.sheet.systems)
        print('PASS: independent improved variant, A/B playback and undo, preserved edits',conflicts)
    window.close()
    pump()
    assert all(fingerprint(folder/name)==h for name,h in protected.items())
    print('PASS: direct measure navigation and per-beat clock in the editor')


def check_clip(run,recorded,voice):
    from collections import Counter
    expected=Counter((key,f.active[key]) for f in run.line.frames for key in f.attacks)
    actual=Counter((key,v) for _,_,key,v,_,_ in recorded)
    assert expected==actual,(expected-actual,actual-expected)
    assert all(sound==voice and ch==0 and rc==0 for sound,ch,_,_,rc,_ in recorded)
    assert any(any(block) for *_,block in recorded)
    print('PASS',len(recorded),'rendered attacks and velocities in the selected SoundFont')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--app',type=Path,default=ROOT)
    p.add_argument('--song',type=Path,required=True)
    p.add_argument('--screens',type=Path)
    args=p.parse_args()
    with TemporaryDirectory(dir=ROOT/'.build') as d:
        run(args,Path(d))
