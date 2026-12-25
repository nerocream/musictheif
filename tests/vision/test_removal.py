"""Exercise deletion only on disposable copies, never on a library under test."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def run(root, args):
    os.environ['QT_QPA_PLATFORM']='offscreen'
    os.environ['PIANOSCORE_DATA']=str(root)
    # Match the Windows launcher's current directory. Native font loading
    # uses a relative path so CJK installations work with Verovio.
    args.app=args.app.resolve()
    if args.screens:args.screens=args.screens.resolve()
    os.chdir(args.app)
    sys.path.insert(0,str(args.app/'app'))
    from PySide6.QtCore import QTimer
    from ui.common import setup_app, load_json
    from ui.main import Window
    from ui.jobs import Task
    from ui.removal import RemovalDialog, inspect, recycle
    from ui.library import projects
    from fingering.review import save_json
    app=setup_app()
    errors=[]
    def on_error(kind,exc,tb):
        import traceback
        traceback.print_exception(kind,exc,tb)
        errors.append(exc)
        if app.activeModalWidget():app.activeModalWidget().reject()
    sys.excepthook=on_error
    # Use the existing exercise in this temporary profile even if the user's
    # library has no MIDI-only projects. Never depend on private library state.
    sys.path.insert(1,str(ROOT/'tests/vision'))
    from test_piano import exercise
    sample=exercise(root)
    source=root/'用户输入.mid'
    source.write_bytes(b'original input')
    export=root/'另存副本.pdf'
    export.write_bytes(b'copy')
    def fixture(where,stamp):
        dest=where/'示例'/stamp
        dest.mkdir(parents=True)
        for f in ('score.pdf','score.musicxml','performance.mid','score.mscz','score.mid'):
            if (sample/f).is_file():shutil.copyfile(sample/f,dest/f)
        data=load_json(sample/'run.json')
        data.update(source=str(source),status='complete',title='长夜小练习',output=str(dest))
        save_json(dest/'run.json',data)
        return dest
    older=fixture(root/'output','20261221-120000-mid')
    project=fixture(root/'output','20261222-120000-mid')
    elsewhere=fixture(root/'外部','20261222-150000-mid')
    test_trash=root/'fake-trash'
    (project/'revisions/take').mkdir(parents=True)
    (project/'revisions/take/edits.json').write_text('{}')
    def only_temp(p):
        assert p==project and p.is_relative_to(root)
        p.rename(test_trash)
    def expect_error(fn):
        try:fn()
        except (ValueError,OSError):return
        raise AssertionError('operation should have been rejected')
    def pump():
        for _ in range(6):app.processEvents()
        if errors:raise errors[0]
    def shot(w,name):
        if args.screens:
            args.screens.mkdir(parents=True,exist_ok=True)
            assert w.grab().save(str(args.screens/(name+'.png')))
    with patch('credentials.read_key',return_value=''),patch('pianoplayer.Piano'),patch('ui.removal.warning') as warn:
        win=Window(data=root)
        win.resize(1080,720)
        win.show()
        win.library()
        pump()
        assert win.collection.remove.isEnabled() and len(win.collection.items)==2
        shot(win,'library')
        # Revisit a library without touching run.json. The selection and cached
        # table must always reflect the current files on disk.
        def edition(path):
            win.library()
            pump()
            i=next(i for i,(p,_) in enumerate(win.collection.items) if p==path)
            return win.collection.table.item(i,2).text()
        with patch('ui.library.set_cell',side_effect=AssertionError('rewrote unchanged rows')):
            assert edition(older)=='原稿'
        draft=older/'fingering_draft.pdf'
        shutil.copyfile(older/'score.pdf',draft)
        assert edition(older)=='指法候选'
        win.collection.mode.setCurrentIndex(win.collection.mode.findData('finger'))
        assert [f for f,_ in win.collection.items]==[older]
        win.collection.mode.setCurrentIndex(0)
        confirmed=older/'confirmed'/'version1'/'fingering.pdf'
        confirmed.parent.mkdir(parents=True)
        draft.rename(confirmed)
        assert edition(older)=='已确认'
        win.home()
        win.homepage.search.setText('长夜')
        pump()
        assert any(t.file==confirmed for t in win.homepage.recent.tiles if t.isVisible() and t.folder==older)
        win.homepage.search.clear()
        result=older/'revisions'/'version2'/'result.json'
        result.parent.mkdir(parents=True)
        result.write_text('{}')
        assert edition(older)=='修订版'
        other=load_json(older/'run.json')
        other['title']='更新过的练习曲名称'
        save_json(older/'run.json',other)
        win.collection.search.setText('更新过的练习曲名称')
        assert edition(older)=='修订版' and win.collection.table.rowCount()==1
        win.collection.search.clear()
        pump()
        assert len(projects(win))==2
        print('Version, saved revision, cover and search refresh OK')
        win.open_score(project)
        win.show_review()
        pump()
        assert win.review_page.folder==project
        win.review_page.busy_export=True
        expect_error(lambda:inspect(win,project))
        win.review_page.busy_export=False
        win.home()
        pump()
        win.jobs.tasks=[Task({'src':str(project)},'retry',state='等待中')]
        expect_error(lambda:inspect(win,project))
        win.jobs.tasks=[Task({'src':str(source)},'test',state='已完成',dest=project)]
        tmp=project/'原视频.mp4'
        tmp.write_bytes(b'video')
        expect_error(lambda:inspect(win,project))
        tmp.rename(root/'protected.mp4')
        nested=project/'revisions/take/另存的乐谱.pdf'
        nested.write_bytes(b'save as')
        expect_error(lambda:inspect(win,project))
        nested.rename(root/'extra-export.pdf')
        with patch('ui.removal._is_link',side_effect=lambda p:p==project/'revisions'):
            expect_error(lambda:inspect(win,project))
        meta=load_json(project/'run.json')
        for updates in (dict(status='running'),dict(output=str(elsewhere)),dict(source=str(project/'score.mid'))):
            save_json(project/'run.json',dict(meta,**updates))
            expect_error(lambda:inspect(win,project))
        save_json(project/'run.json',meta)
        assert inspect(win,project).external is False
        def cancel():
            dialog=app.activeModalWidget()
            assert isinstance(dialog,RemovalDialog)
            assert dialog.cancel.isDefault() and not dialog.confirm.isDefault()
            shot(dialog,'confirm')
            dialog.cancel.click()
        QTimer.singleShot(40,cancel)
        assert not win.remove_score(project)
        pump()
        assert project.exists() and not warn.called
        def confirm():app.activeModalWidget().confirm.click()
        with patch('ui.removal.recycle',side_effect=OSError('occupied')):
            QTimer.singleShot(20,confirm)
            assert not win.remove_score(project)
        assert project.exists() and warn.called and win.review_page
        warn.reset_mock()
        def change():
            save_json(project/'revisions/take/edits.json',dict(labels={'0':'L1'}))
            confirm()
        with patch('ui.removal.recycle') as recycled:
            QTimer.singleShot(30,change)
            assert not win.remove_score(project) and not recycled.called
        assert warn.called
        win.show_score()
        win.menus.removal_action()
        with patch('ui.removal.recycle',side_effect=only_temp):
            QTimer.singleShot(25,confirm)
            win.menus.remove.trigger()
        pump()
        assert not project.exists() and (test_trash/'revisions/take/edits.json').is_file()
        assert not win.review_page and not win.detail.folder and not win.detail.pages.doc
        assert not win.bar.tabs[1].isEnabled() and not win.jobs.tasks[0].dest
        assert len(projects(win))==len(win.collection.items)==1 and older.exists()
        assert not win.queue.go.isVisible()
        win.open_score(elsewhere,remember=True)
        win.library()
        win.collection.table.selectRow(next(i for i,(p,_) in enumerate(win.collection.items) if p==elsewhere))
        assert '移出列表' in win.collection.remove.text()
        with patch('ui.removal.recycle') as recycled:
            QTimer.singleShot(35,confirm)
            win.collection.remove.click()
            assert not recycled.called
        assert (elsewhere/'run.json').exists() and len(projects(win))==1
        assert not load_json(win.pref_file).get('imports')
        assert source.read_bytes()==b'original input' and export.read_bytes()==b'copy'
        assert (root/'protected.mp4').read_bytes()==b'video'
        assert (root/'extra-export.pdf').read_bytes()==b'save as'
        win.close()
        pump()
        print('Library / delete / cancel / active work / changes / rollback / external projects OK')
    if args.native:
        # Never invoke the OS on anything from the user's library.
        folder=Path(tempfile.mkdtemp(prefix='拾谱回收站验证-',dir=root))
        assert folder.resolve().parent==root.resolve() and folder.name.startswith('拾谱回收站验证-')
        (folder/'测试.txt').write_text('Disposable test only')
        recycle(folder)
        assert not folder.exists()
        print('Windows recycle API OK')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--screens',type=Path)
    parser.add_argument('--native',action='store_true')
    with tempfile.TemporaryDirectory(prefix='library-test-',dir=ROOT/'.build') as scratch:
        run(Path(scratch),parser.parse_args())
