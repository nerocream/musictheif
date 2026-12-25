"""Exercise the real Qt transport and its worker with a silent test device."""
import argparse
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
import time

ROOT=Path(__file__).resolve().parents[2]


class SilentPiano:
    def __init__(self):
        self.fail=False

    def connect(self):
        if self.fail:
            self.fail=False
            raise OSError('test device disconnected')

    def close(self):pass
    def silence(self,channel):pass
    def press(self,channel,key,velocity):pass
    def lift(self,channel,key):pass
    def pedal(self,channel,down):pass


def check(args,work):
    os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=str(work))
    sys.path.insert(0,str(args.app.resolve()/'app'))
    from PySide6.QtCore import Qt,QEvent,QPointF
    from PySide6.QtGui import QMouseEvent
    from ui.common import setup_app
    from ui.main import Window

    project=work/'output/copy/test'
    project.mkdir(parents=True)
    for name in ('run.json','score.pdf','score.musicxml'):
        shutil.copyfile(args.song/name,project/name)
    xml=project/'score.musicxml'
    app=setup_app()
    errors=[]
    previous=sys.excepthook
    sys.excepthook=lambda kind,error,tb:errors.append(error)
    w=Window(data=work)
    tr=w.transport
    track=tr.track
    device=SilentPiano()
    tr.player.factory=lambda:device
    tr.player.prepare=lambda:None

    def pump(until=lambda:True):
        deadline=time.monotonic()+5.
        while True:
            app.processEvents()
            if errors:raise errors[0]
            if until():return
            assert time.monotonic()<deadline,'Timed out waiting for player'
            time.sleep(.003)

    def drag(kind,fraction):
        pt=QPointF(7+(track.width()-14)*fraction,track.height()/2)
        button=Qt.NoButton if kind==QEvent.MouseMove else Qt.LeftButton
        buttons=Qt.NoButton if kind==QEvent.MouseButtonRelease else Qt.LeftButton
        app.sendEvent(track,QMouseEvent(kind,pt,pt,button,buttons,Qt.NoModifier))

    try:
        w.show()
        w.open_score(project)
        pump(lambda:w.detail.print_index is not None)
        tr.seek(tr.line.duration*.2)
        w.reload()
        assert w.detail.pages.marker and abs(tr.position-tr.line.duration*.2)<1e-6

        # Delay delivery of a failed run's queued Qt error until after retry.
        device.fail=True
        tr.start()
        failed=tr.run
        deadline=time.monotonic()+3
        while not failed.error:
            assert time.monotonic()<deadline
            time.sleep(.002)
        tr.seek(tr.position+.2)
        run=tr.run
        pump(lambda:run.origin is not None and tr.position>run.offset+.08)
        assert tr.run is run and not w.statusBar().currentMessage()
        w.reload()
        assert tr.run is run and tr.timer.isActive()
        # A quick seek should not synchronously finish the PDF index twice.
        assert w.detail.print_index is None
        drag(QEvent.MouseButtonPress,.48)
        drag(QEvent.MouseButtonRelease,.48)
        assert tr.run and w.detail.print_index is None and tr.timer.isActive()
        pump(lambda:w.detail.pages.marker is not None)
        print('PASS stale error ignored, paused marker restored and live refresh uninterrupted')

        for event in (QEvent.UngrabMouse,QEvent.WindowDeactivate,QEvent.FocusOut):
            drag(QEvent.MouseButtonPress,.3)
            drag(QEvent.MouseMove,.4)
            assert track.dragging and tr.was_playing and not tr.run
            app.sendEvent(track,QEvent(event))
            assert not (track.dragging or tr.was_playing or tr.follow_drag.isActive() or tr.run)
            start=track.value()
            tr.toggle()
            pump(lambda:track.value()>start+30)
        drag(QEvent.MouseButtonPress,.5)
        tr.toggle()
        run=tr.run
        drag(QEvent.MouseButtonRelease,.8)
        assert not track.dragging and tr.run is run and run.offset<tr.line.duration*.6
        tr.set_rate(.75)
        pump(lambda:run.speed==.75)
        assert tr.run is run
        print('PASS interrupted drag, resume, play during a drag and speed change in place')

        xml.write_text('<invalid>',encoding='utf8')
        w.reload()
        assert tr.line is None and not tr.run and not tr.timer.isActive()
        assert not tr.play.isEnabled() and w.detail.notation_index() is None
        shutil.copyfile(args.song/'score.musicxml',xml)
        w.reload()
        assert tr.play.isEnabled() and tr.line is not None
        device.fail=True
        tr.start()
        pump(lambda:tr.run is None)
        assert 'test device disconnected' in w.statusBar().currentMessage()
        tr.start()
        pump(lambda:tr.position>.05)
        drag(QEvent.MouseButtonPress,.2)
        w.home()
        pump()
        assert not track.dragging and not tr.follow_drag.isActive() and not tr.run
        assert tr.page is None and not tr.timer.isActive()
        print('PASS bad XML disables playback, retry works, current failures reported and page exit clean')
    finally:
        w.close()
        sys.excepthook=previous
    if errors:raise errors[0]


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--song',type=Path,required=True,help='Local practice project with a printed score')
    with TemporaryDirectory() as tmp:
        check(parser.parse_args(),Path(tmp))
