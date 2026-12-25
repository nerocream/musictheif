"""Exercise the newest-first task table and FIFO worker offline, without media."""
import argparse
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]


def check(target, temp):
    os.environ.update(QT_QPA_PLATFORM='offscreen', PIANOSCORE_DATA=str(temp))
    sys.path.insert(0, str(target.resolve() / 'app'))
    from ui.common import setup_app
    from ui.jobs import Jobs, QueuePanel

    app = setup_app()
    jobs = Jobs(temp)
    window = SimpleNamespace(jobs=jobs, home=Mock(), open_score=Mock())
    panel = QueuePanel(window)
    table = panel.table
    starts = []
    jobs.starting.connect(starts.append)
    panel.show()
    app.processEvents()
    assert panel.current() is None and panel.empty.isVisible()

    # Mock just the worker I/O. Jobs still schedules, emits and finishes tasks.
    with patch('ui.jobs.QProcess.start'), patch.object(jobs, 'receive'), \
            patch('ui.jobs.question', return_value=True):
        try:
            jobs.add(temp / 'a/same.mid')
            jobs.add(temp / 'b/same.mid', device='cpu')
            jobs.add('https://www.bilibili.com/video/BV1Test00003/?p=1')
            first, second, link = jobs.tasks
            app.processEvents()
            assert starts == [0] and panel.current() is first and table.currentRow() == 2
            table.selectRow(1)
            jobs.add(temp / 'latest.pdf')
            assert panel.current() is second and table.currentRow() == 2
            assert [table.item(i, 0).text() for i in range(4)] == [
                'latest.pdf', link.name, second.name, first.name]

            msg = 'DuET · 整理谱面'
            first.message(msg)
            jobs.message.emit(0, msg)
            with patch.object(first, 'elapsed', return_value=75):
                panel.tick()
            assert table.item(3, 3).text() == '01:15' and table.item(0, 3).text() == '00:00'
            assert table.item(3, 2).text() == first.phase and table.item(0, 2).text() == '准备'
            assert msg not in panel.log.toPlainText()
            panel.select_task(0)
            assert panel.current() is first and msg in panel.log.toPlainText()
            assert panel.progress.value() == first.pct

            table.selectRow(2)
            # A confirmation dialog can outlive a change to the selected row.
            def confirm(*args):
                table.selectRow(0)
                return True
            with patch('ui.jobs.question', side_effect=confirm):
                panel.stop.click()
            assert second.state == '已取消' and not jobs.aborted
            assert table.item(2, 1).text() == second.state and jobs.tasks[3].state == '等待中'
            table.selectRow(2)
            panel.retry.click()
            assert table.currentRow() == 0 and panel.current() is jobs.tasks[4]
            assert jobs.tasks[4].args == second.args and jobs.tasks[4].state == '等待中'

            jobs.pending_done = temp
            (temp / 'score.pdf').touch()
            jobs.finish(0)
            table.selectRow(4)
            panel.go.click()
            window.open_score.assert_called_once_with(temp, notices=first.notes)
            app.processEvents()
            assert starts == [0, 2] and panel.current() is link
            jobs.finish(1)
            table.selectRow(2)
            assert panel.current() is link and panel.associate.isVisible()
            local = str(temp / 'copy.mp4')
            def choose(*args):
                table.selectRow(0)
                return local, ''
            with patch('PySide6.QtWidgets.QFileDialog.getOpenFileName', side_effect=choose):
                panel.associate.click()
            assert table.currentRow() == 0 and panel.current() is jobs.tasks[5]
            assert jobs.tasks[5].args == dict(link.args, local_copy=local)
            for index in (3, 4, 5):
                app.processEvents()
                assert jobs.active == index and panel.current() is jobs.tasks[index]
                jobs.finish(1)
            app.processEvents()
            assert starts == [0, 2, 3, 4, 5] and jobs.active == -1

            # Long batches should still show the newest job when the next
            # task to run is far below the first screen.
            panel.hide()
            for j in range(20):
                jobs.add(temp / f'batch-{j}.mid')
            panel.show()
            app.processEvents()
            assert panel.current() is jobs.tasks[6] and table.currentRow() == 19
            assert table.rowAt(1) == 0 and table.item(0, 0).text() == 'batch-19.mid'
            for j in range(7, 26):
                jobs.cancel(j)
            jobs.finish(1)
            app.processEvents()
            assert jobs.active == -1
        finally:
            panel.close()
            if jobs.scratch:
                jobs.scratch.cleanup()
    print('PASS newest first, FIFO, selection, progress, logs, result, cancel, retry and local copy')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--app', type=Path, default=ROOT)
    with TemporaryDirectory() as folder:
        check(parser.parse_args().app, Path(folder))
