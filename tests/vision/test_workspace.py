"""Offline regression checks for the two native themes and linked score review.

Use an isolated profile and a disposable copy of an existing generated task.
Paths are passed explicitly to test either the source tree or a packaged build.
"""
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

ROOT = Path(__file__).resolve().parents[2]


def run(args, temp):
    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    os.environ['PIANOSCORE_DATA'] = str(temp)
    sys.path.insert(0,str(args.app.resolve()/'app'))
    if args.screens:args.screens=args.screens.resolve()
    os.chdir(args.app.resolve())
    from PySide6.QtCore import Qt, QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from ui.common import setup_app, load_json
    from ui.main import Window
    from ui.chrome import Menus,DocumentBar
    from ui.review import Review
    from ui.sheet import ScoreIndex, document
    from ui.theme import colors
    from engine import fingerprint
    from fingering.review import load

    app = setup_app()
    errors = []
    def exception(ty,value,tb):
        traceback.print_exception(ty,value,tb)
        errors.append(value)
    sys.excepthook = exception
    def pump(duration=.11):
        end = time.monotonic()+duration
        while time.monotonic()<end:
            app.processEvents()
            if errors:raise errors[0]
            time.sleep(.006)
    def shot(w,screen):
        pump(.22)
        assert w.isVisible()
        # High-DPI sheets and thumbnails are rendered by separate GUI timers.
        # Wait for the visible queue itself, not a presumed machine speed.
        limit=time.monotonic()+8
        if screen=='score':
            reader=w.detail.pages
            pump(.14)
            while (reader.timer.isActive() or reader.queue.isActive() or
                   reader.scroll.horizontalScrollBar().isVisible()):
                assert time.monotonic()<limit, 'PDF preview did not settle'
                pump(.05)
            for i in range(min(4,reader.list.count())):
                assert reader.list.item(i).data(Qt.UserRole), 'missing page thumbnail'
            assert reader.render_key[1]==reader.fit_width()
            assert reader.scroll.verticalScrollBar().value()==0
        if screen=='home':
            while w.homepage.recent.loader.isActive() or w.homepage.recent.reflow.isActive():
                assert time.monotonic()<limit, 'Covers did not settle'
                pump(.05)
            tiles=[t for t in w.homepage.recent.tiles if t.isVisible()]
            assert len({(t.y(),t.height()) for t in tiles})==1, 'uneven cover row'
        if args.screens:
            args.screens.mkdir(parents=True,exist_ok=True)
            dest = args.screens/(app.property('shipuTheme')+'-'+screen+'.png')
            assert w.grab().save(str(dest))
    sources = sorted((ROOT/'output').glob('*/*/run.json'),reverse=True)
    folders = [p.parent for p in sources if (p.parent/'score.pdf').exists()]
    song = next(p for p in folders if (p/'fingering_draft.pdf').is_file() and
                load_json(p/'run.json').get('score',{}).get('pdf_pages',0)>=2)
    before = {p:fingerprint(p) for p in [song/'score.pdf',song/'score.musicxml',
               song/'performance.mid',song/'vision/fingering.json',song/'fingering_draft.pdf']}
    copy = temp/'output'/'copy'/'trial'
    shutil.copytree(song,copy)
    meta = load_json(copy/'run.json')
    meta['video_removed'] = True
    (copy/'run.json').write_text(json.dumps(meta,ensure_ascii=False),encoding='utf8')
    # A fresh set of annotations belongs only to the test copy.
    (copy/'vision/decisions.json').write_text('{"labels":{},"changes":[]}',encoding='utf8')
    with patch('credentials.read_key',return_value=''),patch('pianoplayer.Piano'):
        win = Window(data=temp)
        win.resize(1440,900)
        win.show()
        win.jobs.output = ROOT/'output'
        win.home()
        h = win.homepage
        assert win.theme=='light' and not win.bar.tabs[1].isEnabled()
        shot(win,'home')
        assert all(t.pix and not t.pix.isNull() for t in h.recent.tiles if t.isVisible())
        h.list_view.click()
        assert h.recent.table.isVisible() and h.recent.table.rowCount()>0
        h.grid_view.click()
        assert h.recent.grid.isVisible()
        h.link.setText('https://www.bilibili.com/video/BV1Test00004/')
        h.search.setText(meta['title'][:3])
        win.menus.switch.click()
        assert h.link.text().startswith('https://') and h.go.isEnabled()
        assert h.search.text() and win.theme=='dark' and colors['window']=='#25262a'
        assert win.menus.choices['dark'].isChecked()
        h.link.clear()
        h.search.clear()
        shot(win,'home')
        win.open_score(copy)
        d = win.detail
        assert win.stack.currentWidget() is d and win.bar.tabs[2].isEnabled()
        shot(win,'score')
        assert not d.pages.pic.pixmap().isNull() and d.pages.list.item(0).data(Qt.UserRole)
        d.pages.list.setCurrentRow(1)
        d.pages.plus.click()
        pump()
        assert d.pages.page==1 and d.pages.zoom>1
        zoom = d.pages.zoom
        d.focus.click()
        assert not d.inspector.isVisible() and not d.thumbs.isVisible()
        win.menus.choices['light'].trigger()
        pump()
        assert d.pages.zoom==zoom and d.pages.page==1 and d.focus.isChecked()
        d.focus.click()
        assert d.inspector.isVisible() and d.thumbs.isVisible()
        d.pages.number.setValue(1)
        d.pages.fit()
        shot(win,'score')
        assert d.pages.page==0 and d.pages.zoom==1.0
        d.more.click()
        assert d.extra.isVisible()
        d.info_tab.click()
        d.versions.setCurrentIndex(0)
        assert d.stem.name=='score'
        ix=d.versions.findData(str(d.folder/'fingering_draft'))
        assert ix>0
        d.versions.setCurrentIndex(ix)
        assert d.stem.name=='fingering_draft'
        print('Home, search, switching themes, real thumbnails, page jumps, zoom, panels and versions passed',flush=True)
        win.bar.tabs[2].click()
        pump(.3)
        dlg=win.review_page
        assert isinstance(dlg,Review) and not dlg.isWindow() and dlg.window() is win
        assert win.stack.currentWidget() is dlg and app.activeModalWidget() is None
        assert len(win.findChildren(Menus))==len(win.findChildren(DocumentBar))==1
        # The first visible layout and a splitter resize may request distinct
        # systems. Wait for the selected note in the rendered layout itself.
        limit=time.monotonic()+6
        while dlg.sheet.timer.isActive() or dlg.note.uid not in dlg.sheet.positions:
            assert time.monotonic()<limit,(dlg.note.uid,dlg.sheet.range,dlg.sheet.message,dlg.notice.full)
            pump(.05)
        shot(win,'edit')
        dlg.finger_tab.click()
        pump()
        shot(win,'review')
        count = len(dlg.rows)
        first = dlg.current
        assert dlg.keymap.note==first['midi'] and dlg.fingers[dlg.suggestion(first)].isEnabled()
        assert not any(b.isChecked() for b in dlg.fingers.values()),'Unaccepted proposals should not look accepted'
        win.menus.switch.click()
        assert win.theme=='dark' and dlg.current==first and dlg.note.uid in dlg.sheet.positions
        assert win.menus.choices['dark'].isChecked()
        shot(win,'review')
        dlg.next.click()
        pump()
        assert dlg.current==dlg.rows[1]
        # Verify the overlay in both directions on a score with visible neighbouring notes.
        pos=dlg.sheet.positions.get(first['score']['xml_index'])
        if pos is not None:
            event = QMouseEvent(QEvent.MouseButtonPress,pos,pos,Qt.LeftButton,Qt.LeftButton,Qt.NoModifier)
            app.sendEvent(dlg.sheet,event)
            assert dlg.current==first
        else:
            dlg.prev.click()
        dlg.adopt.click()
        assert len(dlg.rows)==count-1 and first!=dlg.current
        assert load(copy)[1]['labels'][str(first['input_id'])]==dlg.suggestion(first)
        dlg.revert_btn.click()
        assert dlg.current==first and len(dlg.rows)==count and not load(copy)[1]['labels']
        dlg.redo_btn.click()
        assert load(copy)[1]['labels'][str(first['input_id'])]==dlg.suggestion(first)
        dlg.revert()
        dlg.fingers['L2'].click()
        assert load(copy)[1]['labels'][str(first['input_id'])]=='L2'
        dlg.revert()
        dlg.diff_tab.click()
        assert dlg.diff
        dlg.finger_tab.click()
        assert not dlg.diff
        dlg.keyboard_toggle.click()
        assert not dlg.keymap.isVisible()
        dlg.keyboard_toggle.click()
        for width,height in [(900,610),(1130,720),(1440,900)]:
            win.resize(width,height)
            pump()
            assert dlg.picker.isVisible() and dlg.table.horizontalScrollBar().maximum()==0
            assert dlg.fingers['R5'].isVisibleTo(dlg)
            assert dlg.fingers['R5'].mapTo(dlg.scroll.viewport(),dlg.fingers['R5'].rect().bottomRight()).y() <= dlg.scroll.viewport().height()
        print('Review, score click, keyboard, manual decisions, undo and compact layout passed',flush=True)
        dlg.note_tab.click()
        shot(win,'edit')
        old=dlg.note.uid
        win.bar.tabs[1].click()
        pump()
        assert win.stack.currentWidget() is win.detail and win.bar.tabs[1].isChecked()
        d.review.click()
        pump()
        assert win.review_page is dlg and dlg.note.uid==old and win.bar.tabs[2].isChecked()
        assert app.activeModalWidget() is None
        win.home()
        for page in (1,2,3,0):
            win.show_page(page)
            pump(.05)
        win.close()
        assert win.detail.pages.doc is None
        assert load_json(temp/'preferences/desktop.json')['theme']=='dark'
        other = Window(data=temp)
        assert other.theme=='dark' and other.menus.choices['dark'].isChecked()
        other.close()
        pump()
        print('Single-window navigation, resource release, settings and persistent theme passed',flush=True)
    assert all(fingerprint(p)==digest and fingerprint(copy/p.relative_to(song))==digest for p,digest in before.items())
    confirmed,examples = 0,0
    for f in folders:
        if not (f/'fingering_draft.pdf').exists() or not (f/'vision/fingering.json').exists():
            continue
        if f!=song and f.parent==song.parent:
            continue
        doc=document(f/'fingering_draft.pdf')
        try:
            mapping=ScoreIndex(doc,f/'score.musicxml')
            rows = [n for n in load(f)[0]['notes'] if n.get('finger')]
            hits = sum(mapping.find(n)[1] is not None for n in rows)
            if rows:
                assert mapping.find(dict(rows[0],midi=-1))[1] is None
                assert mapping.find(dict(rows[0],score=None))==(None,None)
            print(f.name,'mapped',hits,'of',len(rows),flush=True)
            if f==song:
                assert len(rows)>0 and hits==len(rows)
            examples+=1
            confirmed+=hits
        finally:
            doc.close()
    print('Untouched files,',examples,'scores and',confirmed,'registered note positions checked',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--screens',type=Path)
    opts=parser.parse_args()
    with TemporaryDirectory(dir=ROOT/'.build') as directory:
        run(opts,Path(directory))
    print('PASS')
