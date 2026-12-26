"""Delete queue records without touching sources or scores. No media required."""
import argparse
import os
from pathlib import Path
import sys
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


def check(target, temp):
    os.environ.update(QT_QPA_PLATFORM='offscreen', PIANOSCORE_DATA=str(temp))
    sys.path.insert(0, str(target.resolve() / 'app'))
    from PySide6.QtCore import QEvent, QProcess, Qt
    from PySide6.QtGui import QKeyEvent
    from ui.common import setup_app
    from ui.jobs import Jobs, QueuePanel

    app = setup_app()
    jobs = Jobs(temp)
    window = SimpleNamespace(jobs=jobs, home=Mock(), open_score=Mock())
    panel = QueuePanel(window)
    table = panel.table
    panel.resize(820, 640)
    panel.show()
    app.processEvents()

    def wait_until(test):
        deadline = time.perf_counter() + 5
        while not test():
            assert time.perf_counter() < deadline
            app.processEvents()
            time.sleep(.003)

    def trash(row):
        return table.cellWidget(row, 4)

    source = temp / 'duplicate.mid'
    score = temp / 'score.pdf'
    source.write_bytes(b'original')
    score.write_bytes(b'result')
    with patch('ui.jobs.QProcess.start'), patch.object(jobs, 'receive'):
        for _ in range(4):
            jobs.add(source)
        first, second, third, fourth = jobs.tasks
        assert second == third and second is not third
        app.processEvents()
        jobs.pending_done = temp
        jobs.finish(0)
        app.processEvents()
        assert jobs.active == 1 and panel.current() is second
        with patch('ui.jobs.question', return_value=False):
            trash(1).click()
            trash(2).click()
            assert len(jobs.tasks) == 4 and not jobs.aborted
        # Remove an older record while a newer one runs. Its index changes.
        trash(3).click()
        assert jobs.active == 0 and panel.current() is second
        assert jobs.tasks[0] is second and jobs.tasks[1] is third
        assert score.read_bytes() == b'result'
        second.message('DuET · 整理谱面')
        jobs.message.emit(0, second.log[-1])
        assert table.item(2, 2).text() == second.phase
        # A confirmation dialog can outlive a selection change or insertion.
        def confirm(*args):
            table.selectRow(0)
            jobs.add(temp / 'another.pdf')
            return True

        with patch('ui.jobs.question', side_effect=confirm):
            trash(1).click()
        assert jobs.tasks[1] is fourth and panel.current() is fourth
        assert not jobs.aborted and panel.table.rowCount() == 3
        # A completed job must never cancel the next one during confirmation.
        def finish_while_confirming(*args):
            jobs.finish(1)
            app.processEvents()
            assert panel.current() is fourth
            return True

        with patch('ui.jobs.question', side_effect=finish_while_confirming):
            trash(2).click()
        assert jobs.active == 0 and jobs.tasks[0] is fourth and not jobs.aborted
        jobs.cancel(1)
        jobs.finish(1)
        app.processEvents()
        table.selectRow(0)
        table.setFocus()
        app.processEvents()
        app.sendEvent(table, QKeyEvent(QEvent.KeyPress, Qt.Key_Delete, Qt.NoModifier))
        assert len(jobs.tasks) == 1 and panel.current() is fourth
        trash(0).click()
        assert not jobs.tasks and panel.empty.isVisible() and not panel.detail.isVisible()
        assert not panel.log.toPlainText()
        window.open_score.assert_not_called()

    # Real, disposable child processes. Never start the recognition engine.
    launch = QProcess.start
    def fake_engine(proc, *args):
        code = ('import sys,time;sys.stdin.readline();'
                'print(\'@shipu ["log","ready"]\',flush=True);time.sleep(20)')
        launch(proc, sys.executable, ['-I', '-B', '-c', code])

    completed = []
    jobs.completed.connect(completed.append)
    with patch('ui.jobs.QProcess.start', fake_engine), patch('ui.jobs.question', return_value=True):
        try:
            jobs.add(source)
            jobs.add(temp / 'next.mid')
            active, later = jobs.tasks
            wait_until(lambda: 'ready' in active.log)
            scratch = Path(jobs.scratch.name)
            active.dest = temp
            trash(1).click()
            wait_until(lambda: 'ready' in later.log)
            assert active.state == '已取消' and not scratch.exists()
            assert jobs.active == 0 and jobs.tasks == [later] and panel.current() is later
            assert not completed and not jobs.aborted
            trash(0).click()
            wait_until(lambda: not jobs.tasks)
            assert not completed and jobs.active == -1 and jobs.proc is None
            assert panel.empty.isVisible() and not panel.timer.isActive()
        finally:
            if jobs.proc is not None:
                proc = jobs.proc
                proc.kill()
                proc.waitForFinished(4000)
            panel.close()
    assert source.read_bytes() == b'original' and score.read_bytes() == b'result'
    print('PASS delete by identity, Delete shortcut, retained files, running worker cleanup and FIFO')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', type=Path, default=ROOT)
    with TemporaryDirectory() as folder:
        check(parser.parse_args().app, Path(folder))
