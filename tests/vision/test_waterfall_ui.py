"""Exercise the real desktop in isolation. --fresh rebuilds the local sample jobs."""
import argparse
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def run(options,base):
    os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=str(base))
    # Match the Windows launcher's current directory. Native font loading
    # uses a relative path so CJK installations work with Verovio.
    options.app=options.app.resolve()
    if options.screens:options.screens=options.screens.resolve()
    options.runs=options.runs.resolve()
    os.chdir(options.app)
    sys.path.insert(0,str(options.app/'app'))
    sys.path.insert(1,str(Path(__file__).resolve().parent))
    from PySide6.QtCore import Qt,QPointF,QThreadPool,QEvent
    from PySide6.QtGui import QMouseEvent
    from ui.common import setup_app,apply_theme,load_json
    from ui.main import Window
    from ui.library import ImportOptions,Pairing
    from ui.waterfall import Calibration
    from ui.removal import _check_contents
    app=setup_app()
    errors=[]
    def fail(cls,error,tb):
        errors.append(error.with_traceback(tb))
        if app.activeModalWidget():app.activeModalWidget().reject()
    sys.excepthook=fail
    def pump():
        for i in range(6):
            app.processEvents()
            if errors:raise errors[0]
            time.sleep(.017)
    def shot(widget,name):
        pump()
        if options.screens:
            options.screens.mkdir(parents=True,exist_ok=True)
            assert widget.grab().save(str(options.screens/(name+'.png')))
    win=Window()
    win.resize(1260,810)
    win.show()
    def finish_job():
        task=win.jobs.tasks[-1]
        deadline=time.monotonic()+240
        while not task.ended and time.monotonic()<deadline:pump()
        assert task.state=='已完成',task.log
        assert task.dest.is_relative_to(base/'output')
        assert win.detail.folder==task.dest and not win.jobs.scratch
        data=load_json(task.dest/'run.json')
        _check_contents(task.dest,data)
        return task.dest,data
    def project(stem):
        if options.fresh:
            from waterfall_fixture import draw
            clip=base/'samples'/(stem+'.mkv')
            mode={
                'glow':dict(fps=60,glow=True,vfr=True,physical=True,mirror=True),
                'clean':dict(audio=True),
                'mixed':dict(audio=True,fps=60,mixed=True,lead=0.),
            }
            title={'glow':'无声瀑布流','clean':'音条与原声','mixed':'音条与双手'}[stem]
            draw(clip,**mode[stem])
            win.home()
            win.submit([str(clip)],title=title,cloud=False,feedback=False,reuse=False)
            result=finish_job()
            assert any('读取瀑布流' in line for line in win.jobs.tasks[-1].log)
            print('PASS fresh queue',stem,result[1]['waterfall']['events'],flush=True)
            if stem=='glow':shot(win,'queue-finished')
            return result
        folder=sorted((options.runs/stem).glob('*/run.json'))[-1].parent.resolve()
        data=load_json(folder/'run.json')
        _check_contents(folder,data)
        copied=base/'output'/stem/folder.name
        shutil.copytree(folder,copied,ignore=shutil.ignore_patterns('decisions.json'))
        return copied,data
    glow,visual=project('glow')
    clean,acoustic=project('clean')
    mixed,hands=project('mixed')
    win.home()
    shot(win,'home')
    h=win.homepage
    assert h.bars.isChecked() and h.fingering.isChecked() and h.sheet.isChecked()
    with patch.object(win.jobs,'add',return_value=0) as add,patch.object(win,'show_page'):
        for bars in (True,False):
            for fingering in (True,False):
                h.bars.setChecked(bars)
                h.fingering.setChecked(fingering)
                for sheet in (True,False):
                    h.sheet.setChecked(sheet)
                    win.submit([acoustic['source']])
                    assert add.call_args.kwargs['waterfall']==bars
                    assert add.call_args.kwargs['vision']==fingering
                    assert add.call_args.kwargs['sheet']==sheet
                    assert ('仅用音轨' in h.hint.text())==(not bars and not fingering and not sheet)
    settings=ImportOptions(win)
    assert not settings.vision.isChecked() and not settings.bars.isChecked() and not settings.sheet.isChecked()
    settings.reject()
    h.sheet.click()
    h.bars.click()
    h.fingering.click()
    if options.queue and not options.fresh:
        win.submit([visual['source']],title='无声瀑布流',cloud=False,feedback=False,reuse=False)
        dest,data=finish_job()
        task=win.jobs.tasks[-1]
        assert dest!=glow
        assert any('读取瀑布流' in line for line in task.log)
        assert data['scene']['hands']=='absent' and 'vision' not in data and data['visual_only']
        assert data['waterfall']['events']==visual['waterfall']['events']
        shot(win,'queue-finished')
        print('PASS real queue to worker to score, isolated local job',flush=True)
    if options.paired:
        from engine import fingerprint
        midi=ROOT/'tests/春日小练习.mid'
        expected=fingerprint(midi)
        for recording,audible in ((visual,False),(acoustic,True)):
            clip=Path(recording['source'])
            before=fingerprint(clip)
            win.home()
            def fill(dialog):
                dialog.music.setText(str(midi))
                dialog.video.setText(str(clip))
                dialog.begin()
                return dialog.result()
            # Drive the public pairing path with file choices supplied locally.
            with patch.object(Pairing,'exec',fill):
                h.pair()
            dest,data=finish_job()
            assert data['mode']=='midi' and data['scene']['has_audio']==audible
            assert data['waterfall']['status']=='aligned',data['waterfall']
            assert data['scene']['hands']=='absent' and 'vision' not in data
            assert fingerprint(dest/'performance.mid')==expected
            win.detail.open_review()
            pump()
            page=win.review_page
            assert page.available and page.model.bar_rows and page.video_toggle.isChecked()
            # Use an attack where the video and MIDI clocks differ substantially.
            i=next(k for k,r in enumerate(page.rows) if 'bar_x' in r and r['video_s']>3
                   and abs(r['video_s']-r['onset_s'])>.45)
            page.table.selectRow(i)
            for advance in (False,True):
                if advance:page.step_next.click()
                deadline=time.monotonic()+14
                while not page.pix and time.monotonic()<deadline:pump()
                assert page.pix and page.neighbors,page.image.text()
                assert page.audio.isVisible()==audible and page.can_play_original()==audible
                # Check the exact source and seek request without playing audio.
                with patch('fingering.playback.play_audio') as play:
                    if audible:page.audio.click()
                    else:page.play()
                    deadline=time.monotonic()+6
                    while page.audio_job and time.monotonic()<deadline:pump()
                    assert not page.audio_job
                    if audible:
                        play.assert_called_once()
                        source,t=play.call_args.args
                        assert Path(source)==clip and abs(t-page.pos)<.001
                    else:play.assert_not_called()
            shot(win,'paired-'+('sound' if audible else 'silent'))
            assert fingerprint(midi)==expected and fingerprint(clip)==before
            print('PASS paired MIDI, camera audio',audible,'video time',page.pos,flush=True)
        win.home()
    for theme in ('light','dark'):
        apply_theme(theme)
        win.resize(920 if theme=='dark' else 1260,690 if theme=='dark' else 810)
        win.home()
        shot(win,'import-'+theme)
        dlg=Calibration(win,Path(acoustic['source']))
        dlg.show()
        deadline=time.monotonic()+12
        while dlg.worker and time.monotonic()<deadline:pump()
        assert dlg.go.isEnabled(),dlg.note.text()
        assert dlg.settings['low']==21 and dlg.settings['high']==108
        assert len(dlg.view.board.lanes())==88
        assert abs(dlg.settings['line']-.78)<.01
        shot(dlg,'calibration-'+theme)
        area=dlg.view.bounds()
        point=QPointF(area.center())
        for kind,buttons in ((QEvent.MouseButtonPress,Qt.LeftButton),(QEvent.MouseButtonRelease,Qt.NoButton)):
            event=QMouseEvent(kind,point,point,dlg.view.mapToGlobal(point),Qt.LeftButton,buttons,Qt.NoModifier)
            app.sendEvent(dlg.view,event)
        assert abs(dlg.settings['line']-.5)<.01
        dlg.reset.click()
        assert abs(dlg.settings['line']-.78)<.01
        dlg.low.setCurrentIndex(dlg.low.findData(36))
        dlg.high.setCurrentIndex(dlg.high.findData(96))
        dlg.mirror.click()
        assert dlg.settings['mirror'] and len(dlg.view.board.lanes())==61
        dlg.reject()
        win.resize(1260,820)
        for stem,folder,meta in (('glow',glow,visual),('clean',clean,acoustic),('mixed',mixed,hands)):
            win.open_score(folder)
            pump()
            d=win.detail
            assert d.folder==folder
            assert str(meta['waterfall']['events']) in d.bars_info.text()
            d.expand_info(True)
            shot(win,stem+'-'+theme)
            assert d.bars_summary.isVisibleTo(d.extra)
            assert d.bars_score.isHidden()==bool(meta.get('visual_only'))
            assert d.bars_adjust.isVisibleTo(d.extra)
            if meta.get('visual_only'):
                d.open_review()
                pump()
                page=win.review_page
                assert page.audio.isHidden() and not page.can_play_original()
                assert page.model.bar_rows and page.available and page.video_toggle.isChecked()
                index=next(i for i,r in enumerate(page.rows) if r.get('video_s',0) and r['video_s']>3)
                page.table.selectRow(index)
                deadline=time.monotonic()+12
                while not page.pix and time.monotonic()<deadline:pump()
                assert page.pix,page.image.text()
                shot(win,'review-'+theme)
                before=page.pos
                after=page.neighbors[2]
                page.step_next.click()
                deadline=time.monotonic()+10
                while not page.pix and time.monotonic()<deadline:pump()
                assert page.pix and abs(page.pos-after)<.001 and page.pos>before
            else:
                with patch.object(win,'submit') as submit:
                    d.bars_score.click()
                    assert Path(submit.call_args.args[0][0])==folder/'waterfall/visual.mid'
                if stem=='mixed':
                    d.open_review()
                    pump()
                    page=win.review_page
                    page.diff_tab.click()
                    index=next(i for i,r in enumerate(page.rows) if 'bar_x' in r)
                    page.table.selectRow(index)
                    deadline=time.monotonic()+12
                    while not page.pix and time.monotonic()<deadline:pump()
                    assert page.pix and page.kind.text()=='瀑布流',page.image.text()
                    shot(win,'difference-'+theme)
                    page.toggle()
                    assert page.current['id'] in page.edits['changes']
                    page.revert()
                    assert not page.edits['changes']
        win.home()
    win.close()
    assert QThreadPool.globalInstance().waitForDone(10000)
    pump()
    print('PASS import combinations, calibration, dark/light details, silent review and visual edition')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--app',type=Path,default=ROOT)
    p.add_argument('--runs',type=Path,default=ROOT/'.build/waterfall/runs')
    p.add_argument('--screens',type=Path)
    p.add_argument('--queue',action='store_true',help='Also run one silent video through the real worker')
    p.add_argument('--fresh',action='store_true',help='Rebuild all three fixtures and submit via the desktop')
    p.add_argument('--paired',action='store_true',help='Test real MIDI pairing with silent and audible recordings')
    opt=p.parse_args()
    if not opt.fresh and not all(any((opt.runs/k).glob('*/run.json')) for k in ('clean','mixed','glow')):
        opt.fresh=True
    (ROOT/'.build').mkdir(exist_ok=True)
    with TemporaryDirectory(dir=ROOT/'.build',prefix='bar-ui-') as tmp:
        run(opt,Path(tmp))
