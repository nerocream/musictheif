"""Offline desktop compatibility, interrupted exports and queue failures on disposable copies."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def check(target,song,temp):
    os.environ.update(PIANOSCORE_DATA=str(temp),QT_QPA_PLATFORM='offscreen')
    sys.path.insert(0,str(target/'app'))
    os.chdir(target)
    from PySide6.QtCore import QThreadPool
    from ui.common import setup_app
    from ui.detail import copy_export
    from ui.jobs import Jobs,Task
    from ui.main import Window
    from scoreedit import Score
    app=setup_app()
    errors=[]
    sys.excepthook=lambda t,exc,tb:errors.append(exc)

    def make(index,**changes):
        folder=temp/'output'/str(index)/'20260101-110000-mp3'
        folder.mkdir(parents=True)
        for name in ('score.pdf','score.musicxml'):
            shutil.copyfile(song/name,folder/name)
        meta=dict(mode='media',source='demo.mp3',status='complete',title='练习',
                  score={'bars':16,'project_staves':2},output=str(folder))
        meta.update(changes)
        (folder/'run.json').write_text(json.dumps(meta),encoding='utf8')
        return folder

    cases=[
        dict(vision=True),dict(scene=True),dict(origin='local'),dict(scorevideo=True),
        dict(title=['test'],started=None,source=None),dict(audio_seconds='123'),dict(audio_seconds=float('nan')),
        dict(vision={'status':'ready','white_range':[21],'alignment':True,'frames':1,'usable_frames':None}),
        dict(vision={'status':'ready','candidates':'9'},performance={'note_ons':'12'}),
        dict(waterfall={'status':'aligned','repeats':3}),dict(score={'bars':4,'project_staves':'2'}),
        dict(score={'bars':4,'project_staves':None}),dict(music={'status':'ready'}),
        dict(music={'timing_check':{'status':'ready','tracked':10**400}}),
        dict(cloud={'status':[],'usage':None}),dict(vision={'status':'fallback','video':False})]
    with patch('credentials.read_key',return_value=''),patch('ui.main.warning') as alert, \
            patch('ui.detail.warning') as warn:
        w=Window(data=temp)
        w.transport.player.prepare=lambda:None
        w.show()
        try:
            d=w.detail
            for i,case in enumerate(cases):
                folder=make(i,**case)
                (folder/'analysis').mkdir()
                (folder/'analysis/musical.json').write_text('[]')
                before=(folder/'run.json').read_bytes()
                w.open_score(folder)
                assert d.folder==folder and not alert.called and not warn.called,(i,alert.call_args)
                assert (folder/'run.json').read_bytes()==before
            print('PASS legacy summaries, non-finite durations and incomplete analysis')

            folder=make('draft')
            path=folder/'editing/decisions.json'
            path.parent.mkdir()
            path.write_bytes(b'[]')
            w.open_score(folder)
            assert d.folder==folder and not alert.called
            try:Score(folder)
            except ValueError as exc:assert '工作稿' in str(exc)
            else:raise AssertionError('invalid draft accepted')
            assert path.read_bytes()==b'[]'
            broken=make('revision')
            rev=broken/'revisions/01'
            rev.mkdir(parents=True)
            (rev/'result.json').write_text('[]')
            (rev/'score.pdf').write_bytes(b'broken')
            w.open_score(broken)
            assert d.folder==broken and d.stem==broken/'score' and '原稿' in d.notes[0]
            d.versions.setCurrentIndex(1)
            assert d.versions.currentIndex()==0 and d.stem==broken/'score' and warn.called
            assert (rev/'score.pdf').read_bytes()==b'broken'
            warn.reset_mock()
            print('PASS malformed draft protected and broken revision falls back to original')

            good=make('current')
            w.open_score(good)
            w.show_review()
            page=w.review_page
            assert page is not None and w.stack.currentWidget() is page
            previous=(d.folder,d.stem,d.meta,d.pages.doc,w.transport.identity,d.sheet_info)
            invalid=make('invalid',mode='pdf',scorevideo={'status':'fallback','reason':'test'})
            (invalid/'score.pdf').write_bytes(b'broken')
            w.open_score(invalid)
            assert alert.called and w.stack.currentWidget() is page and w.review_page is page
            assert (d.folder,d.stem,d.meta,d.pages.doc,w.transport.identity,d.sheet_info)==previous
            w.show_score()
            alert.reset_mock()
            (good/'run.json').write_text('[]')
            w.reload()
            assert alert.called and d.pages.doc is previous[3]
            print('PASS failed load and reload preserve document, editor and playback identity')

            video=temp/'paired.mp4'
            video.touch()
            for ext,mode in (('mid','midi'),('wav','media')):
                paired=make(ext,source=str(temp/('local.'+ext)),mode=mode,
                            scene={'video':str(video),'hands':'off'})
                w.open_score(paired)
                assert not d.supplement.isHidden()
            video.unlink()
            w.reload()
            assert d.supplement.isHidden()
            print('PASS paired recording lookup and missing file')

            target=temp/'export.pdf'
            target.write_bytes(b'previous')
            def interrupt(src,dest):
                Path(dest).write_bytes(b'part')
                raise OSError('disk full')
            for fault in (patch('shutil.copy2',side_effect=interrupt),
                          patch('engine.publish_file',side_effect=PermissionError('locked'))):
                with fault:
                    try:copy_export(good/'score.pdf',target)
                    except OSError:pass
                    else:raise AssertionError('failed export reported success')
                assert target.read_bytes()==b'previous' and not list(temp.glob('.export-*'))
            copy_export(good/'score.pdf',target)
            assert target.read_bytes()==(good/'score.pdf').read_bytes()
            print('PASS interrupted copy, locked destination and successful export')
        finally:
            w.close()
            QThreadPool.globalInstance().waitForDone(6000)
            app.processEvents()

        jobs=Jobs(temp)
        with patch('ui.jobs.QProcess.start') as start,patch('ui.jobs.QTimer.singleShot'):
            jobs.add('bad.mp3',offset=float('nan'))
            jobs.add('bad.mp3',video=object())
            jobs.add('good.mid',video=Path('camera.mp4'))
            for i in (0,1):
                jobs.start_next()
                assert jobs.active==-1 and not jobs.proc and not jobs.scratch and not start.called
                assert jobs.tasks[i].state=='未完成' and '参数' in jobs.tasks[i].error
            jobs.start_next()
            assert jobs.active==2 and start.call_count==1
            assert json.loads(jobs.payload)['video']=='camera.mp4'
            jobs.finish(1,drain=False)
        for parallel in (False,True):
            task=Task(dict(src='a.mp4'),'test',parallel=parallel)
            for value in ('.. / 1','1 / ...','9'*4500+' / 1','12.5 / 25.0'):
                task.message('PianoLite 已分析 '+value)
            assert task.pct==(60 if parallel else 79)
        assert not errors,errors
        print('PASS invalid options release queue, valid task starts and progress is bounded')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--song',required=True,type=Path,help='Completed local piano exercise')
    args=parser.parse_args()
    with TemporaryDirectory() as scratch:
        check(args.app.resolve(),args.song.resolve(),Path(scratch))
