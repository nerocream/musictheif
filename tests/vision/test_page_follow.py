"""Offscreen PDF navigation against a local multipage project.

Drive the Qt playhead from a fixed test clock. test_piano.py also covers the
real scheduler. No audio output, new score, user settings or network required.
"""
import argparse
from pathlib import Path
import os
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def exercise(app,folder,images):
    from PySide6.QtCore import QEvent,QPoint,QPointF,Qt
    from PySide6.QtGui import QWheelEvent,QMouseEvent,QColor
    from PySide6.QtWidgets import QMessageBox
    from ui.main import Window
    from ui.pages import PLAYBACK_PAGE
    from ui.theme import colors

    errors=[]
    original_hook=sys.excepthook
    sys.excepthook=lambda _,err,tb:errors.append(err.with_traceback(tb))

    def pump(delay=.08):
        until=time.perf_counter()+delay
        while time.perf_counter()<until:
            app.processEvents()
            if errors:raise errors[0]
            if isinstance(app.activeModalWidget(),QMessageBox):
                raise AssertionError(app.activeModalWidget().text())
            time.sleep(.002)

    def shot(name):
        pump(.12)
        if images:
            images.mkdir(parents=True,exist_ok=True)
            assert window.grab().save(str(images/(name+'.png')))

    def click(widget,point):
        for event,buttons in [(QEvent.MouseButtonPress,Qt.LeftButton),(QEvent.MouseButtonRelease,Qt.NoButton)]:
            app.sendEvent(widget,QMouseEvent(event,point,point,Qt.LeftButton,buttons,Qt.NoModifier))
        pump()

    def scroll_page(amount):
        view=pages.scroll.viewport()
        center=QPointF(view.rect().center())
        app.sendEvent(view,QWheelEvent(center,center,QPoint(),QPoint(0,amount),Qt.NoButton,
                                       Qt.NoModifier,Qt.NoScrollPhase,False))
        pump()

    def check(visible,playing):
        pump()
        assert pages.page==visible==pages.list.currentRow()==pages.number.value()-1
        assert pages.render_key[0]==visible and pages.marker[0]==playing
        marks=[i for i in range(pages.list.count()) if pages.list.item(i).data(PLAYBACK_PAGE)]
        assert marks==([playing] if visible!=playing else []),marks
        assert pages.playback_page==(playing if marks else None)
        if visible!=playing:
            assert tr.browsing and d.follow_button.isVisible() and not pages.pic.marker
            assert not d.follow_button.text() and not d.follow_button.icon().isNull()
            assert not hasattr(pages,'locator')
            assert '播放位置' in pages.list.item(playing).data(Qt.AccessibleTextRole)
        else:
            assert not tr.browsing and not d.follow_button.isVisible()
            assert pages.auto_scroll and pages.pic.marker
            assert pages.pic.marker==pages.marker[1]
        assert tr.position==clock.at and tr.track.value()==round(clock.at*1000)

    def tick(bar):
        clock.at=tr.line.bars[bar]+.01
        tr.tick()
        assert tr.run is run and tr.timer.isActive()
        pump()

    def assert_colours(playing):
        # Check the actual delegate pixels in both themes, not just model flags.
        viewport=pages.list.viewport()
        img=viewport.grab().toImage()
        ratio=img.devicePixelRatio()
        for number,token in [(playing,'playback'),(pages.page,'accent')]:
            rect=pages.list.visualItemRect(pages.list.item(number))
            rect=rect.intersected(viewport.rect())
            assert rect.height()>120,rect
            expected=QColor(colors[token])
            pixels=0
            for x in range(rect.left(),rect.right()+1):
                for y in range(rect.top(),rect.bottom()+1):
                    if img.pixelColor(round(x*ratio),round(y*ratio))==expected:pixels+=1
            assert pixels>45,(number,token,pixels)
            if number==playing:
                # Comparing the same thumbnail with its role cleared catches
                # badges, number styling and overlays in either colour scheme.
                item=pages.list.item(number)
                item.setData(PLAYBACK_PAGE,False)
                plain=viewport.grab().toImage()
                item.setData(PLAYBACK_PAGE,True)
                entire=pages.list.visualItemRect(item)
                center=entire.center()
                for x in range(rect.left(),rect.right()+1):
                    for y in range(rect.top(),rect.bottom()+1):
                        dx=abs(x-center.x())
                        dy=abs(y-center.y()+10)
                        if (dx<47 and dy<68) or dy>=77 or dx>=57:
                            point=(round(x*ratio),round(y*ratio))
                            assert img.pixel(*point)==plain.pixel(*point),(x,y,dx,dy)

    clock=SimpleNamespace(at=0.)
    window=Window(data=folder.parents[2])
    tr=window.transport
    def play(line,offset,speed):
        clock.at=offset
        from pianoplayer import Run
        run=Run(line,offset,speed)
        run.position=lambda:clock.at
        return run
    tr.player.play=play
    tr.player.prepare=lambda:None
    try:
        window.resize(1320,850)
        window.show()
        window.open_score(folder)
        d=window.detail
        pages=d.pages
        pump(.45)
        idx=d.notation_index()
        assert idx and len(idx.pages)>=4
        last=len(idx.pages)-1
        starts=[next(i for i,b in enumerate(idx.printed) if b.page==p) for p in range(last+1)]
        tr.start()
        run=tr.run
        for n,bar in enumerate(starts):
            tick(bar)
            check(n,n)
        print('PASS automatic turns',len(starts),'pages')
        # Wheel scrolling holds the visible system, never subsequent systems.
        tick(0)
        pages.fit()
        pump(.16)
        bar=pages.scroll.verticalScrollBar()
        assert bar.maximum()>0
        scroll_page(240)
        assert not tr.browsing
        scroll_page(-240)
        offset=bar.value()
        assert tr.browsing and offset>0
        tick(1)
        assert tr.browsing and bar.value()==offset
        system=next(i for i,b in enumerate(idx.printed) if b.top>idx.printed[0].top+15)
        tick(system)
        check(0,0)
        # If the first glyph on a system is ambiguous, the cursor falls back
        # to the bar. Never mix PDF points and normalized thumbnail positions.
        tick(0)
        d.cursor_at((),system)
        pump()
        x,y,top,bottom,space=pages.pic.marker
        assert y<0 and 0<x<1 and 0<top<bottom<1 and 0<space<1
        px=QPoint(round(x*pages.pic.width()),round((top+bottom)*pages.pic.height()/2))
        view=pages.scroll.viewport()
        assert view.rect().contains(pages.pic.mapTo(view,px))
        tick(system)
        tick(starts[1]-1)
        scroll_page(240 if bar.value() else -240)
        assert tr.browsing
        tick(starts[1])
        check(1,1)
        print('PASS in-page wheel, next system, page boundary and no-op wheel')

        pages.next.click()
        check(2,1)
        assert_colours(1)
        marker=pages.marker
        before=pages.list.viewport().grab(pages.list.visualItemRect(pages.list.item(1))).toImage()
        bitmap=pages.list.item(1).data(Qt.UserRole).cacheKey()
        tick(starts[1]+1)
        check(2,1)
        assert pages.marker!=marker
        assert before==pages.list.viewport().grab(pages.list.visualItemRect(pages.list.item(1))).toImage()
        assert pages.list.item(1).data(Qt.UserRole).cacheKey()==bitmap
        shot('near-light')
        window.set_theme('dark')
        pump(.18)
        check(2,1)
        assert_colours(1)
        shot('near-dark')
        here=QPointF(pages.list.visualItemRect(pages.list.item(1)).center())
        click(pages.list.viewport(),here)
        check(1,1)
        assert tr.run is run
        pages.next.click()
        tick(starts[2])
        check(2,2)
        tick(starts[3])
        check(3,3)
        print('PASS coloured thumbnails, direct click, catching up and continuing')

        window.set_theme('light')
        tick(0)
        pages.number.setValue(last+1)
        check(last,0)
        # A distant playback border must leave the sidebar and its header alone.
        if pages.list.visualItemRect(pages.list.item(0)).bottom()>=0:
            window.resize(1100,590)
            pump(.16)
            pages.list.scrollToBottom()
            pump()
        assert pages.list.visualItemRect(pages.list.item(0)).bottom()<0
        offset=pages.list.verticalScrollBar().value()
        tick(starts[1])
        check(last,1)
        assert pages.list.verticalScrollBar().value()==offset
        shot('offscreen-above')
        pages.list.verticalScrollBar().setValue(0)
        pump()
        assert pages.page==last and pages.list.visualItemRect(pages.list.item(1)).intersects(pages.list.viewport().rect())
        pages.list.verticalScrollBar().setValue(offset)
        pump()
        d.follow_button.click()
        check(1,1)
        assert tr.run is run
        tick(starts[last])
        pages.list.setCurrentRow(0)
        check(0,last)
        assert pages.list.visualItemRect(pages.list.item(last)).bottom()>=pages.list.viewport().height()
        assert tr.run is run
        window.resize(920,590)
        window.set_theme('dark')
        shot('offscreen-below')
        assert window.width()==920 and not d.follow_button.text()
        d.focus.click()
        check(0,last)
        assert not pages.list.isVisible() and d.follow_button.isVisible()
        shot('focus')
        d.follow_button.click()
        check(last,last)
        assert tr.run is run
        d.focus.click()
        pump()
        assert pages.playback_page is None
        print('PASS border-only indicator, distant thumbnails, hidden sidebar and compact layout')

        # Pause while following, turn away, pause-time return and replay.
        tr.pause()
        frozen=tr.position
        pages.back.click()
        check(last-1,last)
        assert frozen==tr.position and not tr.run
        pages.next.click()
        check(last,last)
        assert frozen==tr.position and not tr.run
        tr.start()
        run=tr.run
        pages.back.click()
        check(last-1,last)
        clock.at=tr.line.duration
        tr.tick()
        assert not tr.run
        tr.start()
        run=tr.run
        check(0,0)
        pages.next.click()
        check(1,0)
        tr.beginning()
        check(0,0)
        tr.pause()
        pages.next.click()
        check(1,0)
        window.home()
        pump()
        assert not tr.run and pages.playback_page is None and not pages.marker
        assert not any(pages.list.item(i).data(PLAYBACK_PAGE) for i in range(pages.list.count()))
        assert not errors,errors
        print('PASS pause, resume, end, replay, rewind, leave and marker cleanup')

        # Depart while viewing a different page, between UI ticks. Capture
        # the running clock, not the last slider value or the browsed page.
        window.open_score(folder)
        pump(.45)
        assert tr.position==0
        assert d.notation_index()
        tr.start()
        run=tr.run
        tick(starts[last])
        pages.back.click()
        check(last-1,last)
        clock.at+=.137
        saved=clock.at
        window.home()
        pump()
        assert tr.run is None and not tr.timer.isActive()
        window.open_score(folder)
        check(last,last)
        assert tr.run is None and not tr.play.isChecked()
        tr.start()
        assert clock.at==saved and tr.run is not None
        tr.pause()
        window.home()
        other=folder.parent/'other'
        shutil.copytree(folder,other)
        window.open_score(other)
        assert tr.position==0 and not tr.run
        another=tr.line.bars[starts[1]]+.167
        tr.seek(another)
        window.open_score(folder)
        check(last,last)
        tr.beginning()
        window.home()
        window.open_score(other)
        clock.at=another
        check(1,1)
        window.open_score(folder)
        assert tr.position==tr.track.value()==0 and not tr.run
        for suffix in ('.pdf','.musicxml'):
            shutil.copyfile(folder/('score'+suffix),folder/('fingering_draft'+suffix))
        window.open_score(folder)
        assert d.versions.count()==2
        d.versions.setCurrentIndex(0)
        # The draft can have more systems per page or fewer than the clean
        # edition. Verify the saved time on its actual printed page, then
        # explicitly exercise page two using this edition's own first bar.
        edition=d.notation_index()
        original_page=edition.printed[tr.line.bar_at(another)].page
        second=next(i for i,b in enumerate(edition.printed) if b.page==1)
        for moment,expected_page in ((another,original_page),(tr.line.bars[second]+.167,1)):
            clock.at=moment
            tr.seek(moment)
            check(expected_page,expected_page)
            window.home()
            window.open_score(folder)
            assert d.versions.currentIndex()==0 and tr.position==moment
            check(expected_page,expected_page)
        print('PASS edition-specific pages at saved time and second-page boundary',
              starts[1]+1,second+1)
        tr.forget_position(other)
        window.open_score(other)
        assert tr.position==0
        print('PASS exact home resume, manual browsing, separate scores, pause and explicit rewind')
    finally:
        sys.excepthook=original_hook
        window.close()
        pump()


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--app',type=Path,default=ROOT)
    ap.add_argument('--song',type=Path,required=True)
    ap.add_argument('--screens',type=Path)
    opts=ap.parse_args()
    source=opts.song.resolve()
    screens=opts.screens.resolve() if opts.screens else None
    target=opts.app.resolve()
    sys.path.insert(0,str(target/'app'))
    with tempfile.TemporaryDirectory(prefix='page-test-',dir=ROOT/'.build') as td:
        temp=Path(td)
        os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=td)
        folder=temp/'output'/'copy'/'score'
        folder.mkdir(parents=True)
        for name in ('run.json','score.musicxml','score.pdf','score.mscz','score.mid',
                     'fingering_draft.pdf','fingering_draft.musicxml'):
            if (source/name).is_file():shutil.copy2(source/name,folder/name)
        os.chdir(target)
        from ui.common import setup_app
        with patch('credentials.read_key',return_value=''):
            exercise(setup_app(),folder,screens)
