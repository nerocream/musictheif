"""Offscreen completion UI, including the real worker with a local silent screen."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time
import traceback
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def check(opts,temp):
    target=opts.app.resolve()
    sheet=opts.song.resolve()
    printed=opts.printed.resolve() if opts.printed else None
    recording=opts.recording.resolve() if opts.recording else None
    screens=opts.screens.resolve() if opts.screens else None
    os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=str(temp))
    os.chdir(target)
    sys.path[:0]=[str(target/'app'),str(ROOT/'tests/vision')]
    from PySide6.QtCore import QTimer,QThreadPool
    from PySide6.QtWidgets import QLabel,QDialog
    from engine import fingerprint
    from ui.common import setup_app
    from ui.main import Window
    from ui.jobs import Task
    app=setup_app()
    errors=[]
    def hook(cls,error,tb):
        traceback.print_exception(cls,error,tb)
        errors.append(error)
    sys.excepthook=hook
    def pump(delay=.2):
        end=time.monotonic()+delay
        while time.monotonic()<end:
            app.processEvents()
            if errors:raise errors[0]
            assert not app.activeModalWidget()
            time.sleep(.005)
    def shot(name,widget=None):
        if screens:
            screens.mkdir(parents=True,exist_ok=True)
            assert (widget or w).grab().save(str(screens/(name+'.png')))
    def inspect(button):
        seen=[]
        def check_dialog():
            dlg=app.activeModalWidget()
            try:
                assert isinstance(dlg,QDialog) and dlg.windowTitle()=='制谱提示'
                rows={label.text():label for label in dlg.findChildren(QLabel)}
                for note in d.notes:
                    text=rows[note]
                    assert text.isVisible() and text.height()>=text.heightForWidth(text.width())
                shot('all',dlg)
                seen.extend(d.notes)
            finally:
                if dlg:dlg.reject()
        QTimer.singleShot(100,check_dialog)
        button.click()
        pump()
        assert tuple(seen)==d.notes
    protected=[sheet/'score.pdf',sheet/'score.musicxml',sheet/'run.json']
    before=list(map(fingerprint,protected))
    def fixture(name,**values):
        dest=temp/'output'/'sample'/name
        dest.mkdir(parents=True)
        for src in protected[:-1]:shutil.copyfile(src,dest/src.name)
        meta=json.loads(protected[-1].read_text('utf8'))
        meta.update(status='complete',title='识别测试',mode='media',source=str(temp/'test.mkv'),
                    output=str(dest),fingering=False,requested=dict(vision=True,sheet=True,waterfall=True),
                    scene=dict(hands='absent',fingers_requested=True))
        meta.update(values)
        (dest/'run.json').write_text(json.dumps(meta,ensure_ascii=False),'utf8')
        return dest
    def finish(folder,code=0,cancel=False):
        task=Task(dict(src='test.mkv',vision=True),'完成提示测试',state='处理中')
        jobs.active=len(jobs.tasks)
        jobs.tasks.append(task)
        jobs.proc=SimpleNamespace(readAllStandardOutput=lambda:b'',deleteLater=lambda:None)
        jobs.pending_done=folder
        jobs.aborted=cancel
        jobs.finish(code)
        pump(.35)
        return task
    def submit(video,**opts):
        w.submit([str(video)],device='cpu',cloud=False,**opts)
        return wait_for(jobs.tasks[-1])
    def wait_for(t):
        end=time.monotonic()+240
        while t.state in ('等待中','处理中'):
            pump(.06)
            assert time.monotonic()<end,'worker timeout'
        pump(.4)
        assert t.state=='已完成',t.error
        return t
    with patch('credentials.read_key',return_value=''):
        w=Window(data=temp)
        d=w.detail
        jobs=w.jobs
        try:
            w.show()
            w.resize(1120,710)
            w.show_page(1)
            missing=fixture('absent')
            original=fingerprint(missing/'run.json')
            t=finish(missing)
            assert w.stack.currentIndex()==4 and d.folder==missing
            assert t.notes==d.notes and len(d.notes)==1 and d.notice.isVisible()
            assert '演奏者的手' in d.notice_text.text() and not d.notice_all.isVisible()
            assert t.pct==100 and t.state=='已完成' and not t.error
            shot('absent')
            d.notice_close.click()
            pump()
            assert not d.notice.isVisible() and d.notice_link.isVisible()
            w.reload()
            assert not d.notice.isVisible()
            w.library()
            w.open_score(missing)
            pump()
            assert d.notice_link.isVisible() and not d.notice.isVisible()
            inspect(d.notice_link)
            assert fingerprint(missing/'run.json')==original
            print('PASS successful job, immediate notice, dismissal, reopen, original metadata intact')
            w.home()
            mixed=fixture('many',scorevideo=dict(status='not_found'),waterfall=dict(status='not_found'),
                          feedback=dict(status='skipped',reason='装饰音'),comparison=dict(comparison='ImportError'))
            t=finish(mixed)
            assert w.stack.currentIndex()==0 and t.notes[0] in w.statusBar().currentMessage()
            assert len(t.notes)==4 and t.notes[-1] in t.log[-1]
            w.show_page(1)
            w.queue.table.selectRow(0)
            pump()
            assert w.queue.current() is t and '4 项' in w.queue.table.item(0,2).text()
            assert w.queue.now.text()==t.notes[0]
            assert all(x in w.queue.log.toPlainText() for x in t.notes)
            shot('queue')
            w.queue.go.click()
            pump()
            w.resize(920,590)
            w.set_theme('dark')
            pump()
            assert d.notes==t.notes and d.notice.isVisible() and d.notice_all.isVisible()
            assert w.width()==920 and w.height()==590
            inspect(d.notice_all)
            shot('compact-dark')
            print('PASS background, task-specific details, complete list, compact dark layout')
            w.set_theme('light')
            w.show_page(1)
            healthy=fixture('off',scene=dict(hands='off'),requested=dict(vision=False,sheet=False,waterfall=False))
            t=finish(healthy)
            assert not t.notes and not d.notice.isVisible() and not d.notice_link.isVisible()
            w.show_page(1)
            assert finish(healthy,1).state=='未完成'
            assert finish(healthy,1,True).state=='已取消'
            assert w.stack.currentIndex()==1 and not any(t.notes for t in jobs.tasks[-2:])
            w.open_score(missing)
            pump()
            finish(missing)
            assert d.notice.isVisible()
            print('PASS opt-out, failure, cancellation, already-open preview')
            if printed:
                copy=temp/'output'/'printed'/printed.name
                shutil.copytree(printed,copy)
                meta=json.loads((copy/'run.json').read_text('utf8'))
                meta['output']=str(copy)
                (copy/'run.json').write_text(json.dumps(meta,ensure_ascii=False),'utf8')
                count=meta['scorevideo']['fingers']
                assert count>0 and meta['scene']['hands']=='absent'
                w.resize(920,590)
                w.show_page(1)
                task=finish(copy)
                assert d.notice.isVisible() and d.sheet_stem
                assert f'{count} 处指法' in task.notes[0] and '实际用指' in task.notes[0]
                assert d.notice_text.text()==task.notes[0]
                assert d.notice_text.height()>=d.notice_text.heightForWidth(d.notice_text.width())
                assert not app.activeModalWidget()
                shot('printed-only')
                print('PASS printed candidates and actual fingering kept distinct',count)
            if recording:
                original=fingerprint(recording)
                w.resize(1180,760)
                task=submit(recording,vision=True,sheet=False,waterfall=False,compare=False,feedback=False)
                meta=json.loads((task.dest/'run.json').read_text('utf8'))
                assert meta['scene']['hands']=='absent' and meta['scene']['has_audio']
                assert meta['requested']['vision'] and not meta['fingering']
                assert meta['score']['bars'] and (task.dest/'score.pdf').is_file()
                assert not meta.get('vision') and not (task.dest/'vision').exists()
                assert len(task.notes)==1 and '演奏者的手' in task.notes[0]
                assert d.notice.isVisible() and d.notice_text.text()==task.notes[0]
                assert fingerprint(recording)==original
                shot('audio-video')
                print('PASS video with audio, no hands, usable score and no full hand analysis',meta['score']['bars'])
                midi=sheet/'performance.mid'
                original=fingerprint(midi)
                flags=dict(sheet=False,waterfall=False,compare=False,feedback=False)
                single=submit(midi,vision=True,**flags)
                assert len(single.notes)==1 and '未配对' in single.notes[0] and d.notice.isVisible()
                reused=submit(midi,vision=False,**flags)
                assert reused.dest==single.dest and not reused.notes and not d.notice.isVisible()
                assert fingerprint(midi)==original
                print('PASS unpaired MIDI with and without finger request, same verified artifact')
            if opts.live:
                from sheet_fixture import make
                video=temp/'仅有画面谱.mkv'
                make(protected[0],video)
                media=fingerprint(video)
                w.resize(1150,735)
                options=dict(vision=True,sheet=True,waterfall=True,compare=True,feedback=True)
                live=submit(video,**options)
                meta=json.loads((live.dest/'run.json').read_text('utf8'))
                assert meta['requested']==dict(options,cloud_music=False)
                assert meta['sheet_only'] and not meta['fingering'] and meta['scene']['hands']=='absent'
                assert not (live.dest/'vision').exists()
                assert d.notice.isVisible() and '演奏者的手' in d.notice_text.text()
                assert '演奏音轨' in ''.join(live.notes)
                shot('silent-video')
                print('PASS actual silent screen worker',live.notes,flush=True)
                reuse=submit(video,**options)
                assert reuse.dest==live.dest and reuse.notes==live.notes and d.notice.isVisible()
                quiet=submit(video,vision=False,sheet=True,waterfall=False,compare=False,feedback=False)
                assert quiet.dest!=live.dest and not quiet.notes and not d.notice.isVisible()
                offset=len(jobs.tasks)
                w.submit([str(video)],device='cpu',cloud=False,**options)
                w.submit([str(video)],device='cpu',cloud=False,vision=False,sheet=True,
                         waterfall=False,compare=False,feedback=False)
                w.prefs['vision']=False
                both=jobs.tasks[offset:]
                assert len(both)==2
                wait_for(both[-1])
                assert [a.dest for a in both]==[live.dest,quiet.dest]
                assert both[0].notes==live.notes and not both[1].notes
                assert not d.notice.isVisible() and not w.statusBar().currentMessage()
                w.show_page(1)
                assert w.queue.current() is both[1] and w.queue.table.currentRow()==0
                w.queue.table.selectRow(1)
                pump()
                assert w.queue.current() is both[0] and w.queue.now.text()==live.notes[0]
                w.queue.go.click()
                pump()
                assert d.notice.isVisible() and d.notes==live.notes and d.folder==live.dest
                print('PASS two queued jobs with different options, row selection and no cross-talk')
                assert fingerprint(video)==media
                print('PASS verified reuse with notice and disabled options with no notice')
            assert before==list(map(fingerprint,protected))
        finally:
            if jobs.proc and jobs.active>=0:
                jobs.proc.kill()
                jobs.proc.waitForFinished(5000)
            w.close()
            app.processEvents()
            QThreadPool.globalInstance().waitForDone(15000)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--song',type=Path,required=True)
    parser.add_argument('--printed',type=Path,help='Completed sheet run with printed fingers and no hands')
    parser.add_argument('--recording',type=Path,help='Local video with an audio track but no hands')
    parser.add_argument('--screens',type=Path)
    parser.add_argument('--live',action='store_true')
    with TemporaryDirectory(dir=ROOT/'.build',prefix='completion-') as td:
        check(parser.parse_args(),Path(td))
