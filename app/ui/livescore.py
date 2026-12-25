"""Short, editable grand-staff systems. IDs come from the working MusicXML.

Verovio does local engraving only. Rendering paths and resolving notehead
bounds in the same SVG keeps clicks correct after a respacing or high-DPI zoom.
"""
from collections import OrderedDict
from pathlib import Path
import os
import xml.etree.ElementTree as ET

from PySide6.QtCore import Qt, QRectF, QPointF, Signal, QTimer
from PySide6.QtGui import QPainter, QColor, QPen
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget, QSizePolicy

from .theme import colors
from scoreedit import key_alter
from fingering.mapping import PC

SVG = '{http://www.w3.org/2000/svg}'


def toolkit():
    import verovio
    resources = Path(verovio.__file__).parent/'data'
    # The C++ font loader uses narrow paths on Windows. The launcher sets
    # the application root as cwd, including for a Chinese installation path.
    try:
        rel = os.path.relpath(resources)
    except ValueError:
        rel = str(resources)
    if not rel.isascii():
        # Useful when a test harness is running a packaged app from elsewhere.
        from engine import ROOT
        local = ROOT/'.venv/Lib/site-packages/verovio/data'
        if local.is_dir() and os.path.relpath(local).isascii():
            rel = os.path.relpath(local)
    verovio.setDefaultResourcePath(rel)
    verovio.enableLog(verovio.LOG_ERROR)
    tk = verovio.toolkit()
    tk.setOptions(dict(font='Bravura',header='none',footer='none',breaks='none',
                       pageMarginLeft=30,pageMarginRight=30,pageMarginTop=30,pageMarginBottom=30,
                       adjustPageHeight=True,svgViewBox=True,svgFormatRaw=True,svgTextAsPaths=True))
    return tk


class System:
    def __init__(self, tk, xml):
        if not tk.loadData(xml):
            raise ValueError('无法排版这几个小节。')
        svg = ET.fromstring(tk.renderToSVG(1))
        inner = svg.find(SVG+'svg')
        # Qt's SVG renderer handles a single viewBox. Keep the original
        # coordinates so its transformForElement applies directly to hit tests.
        svg.set('viewBox',inner.attrib.pop('viewBox'))
        inner.tag = SVG+'g'
        targets = {}
        for e in svg.iter():
            if e.tag in (SVG+'path',SVG+'rect',SVG+'ellipse',SVG+'polygon',SVG+'polyline') and e.get('stroke-width'):
                e.set('stroke','black')
            if e.tag!=SVG+'g':
                continue
            name = e.get('id','')
            if not name.startswith('sp') or not name[2:].isdigit():
                continue
            kind = e.get('class')
            if kind=='note':
                head = e.find(SVG+"g[@class='notehead']")
                if head is None:
                    continue
                head.set('id','head'+name)
                targets[int(name[2:])] = head.get('id')
            elif kind in ('rest','mRest'):
                targets[int(name[2:])] = name
        ET.register_namespace('',SVG[1:-1])
        ET.register_namespace('xlink','http://www.w3.org/1999/xlink')
        self.renderer = QSvgRenderer(ET.tostring(svg,encoding='utf-8'))
        if not self.renderer.isValid():
            raise ValueError('谱面暂时无法显示。')
        self.box = self.renderer.viewBoxF()
        self.hits = {}
        for uid,name in targets.items():
            if self.renderer.elementExists(name):
                rect = self.renderer.transformForElement(name).mapRect(self.renderer.boundsOnElement(name))
                if rect.isValid():
                    self.hits[uid] = rect.center()


class LiveScore(QWidget):
    picked = Signal(int)
    turn = Signal(int)
    pitch_dragged = Signal(int,int)
    failed = Signal(str)

    def __init__(self, score):
        super().__init__()
        self.setAccessibleName('可编辑五线谱，点击音符或休止符，方向键修改音高')
        self.setToolTip('滚轮或 PgUp / PgDn 翻谱 · 点击音符试听并定位 · 上下拖动改音 · 空格播放或暂停')
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.setMinimumSize(160,92)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.score = score
        self.uid = self.tk = None
        self.playhead = None
        self.track_playhead = True
        self.zoom = 0
        self.message = ''
        self.positions = {}
        self.steps = {}
        self.drag_enabled = False
        self.drag = self.ghost = None
        self.systems = []
        self.cache = OrderedDict()
        self.range = None
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.engrave)

    @property
    def measures(self):
        default = 2 if self.width()<620 else 3 if self.width()<930 else 4
        return max(1,min(6,default-self.zoom))

    @property
    def anchor(self):
        return self.playhead if self.track_playhead and self.playhead is not None else self.uid

    def select(self, uid, *, browsing=False):
        self.track_playhead = not browsing
        if not browsing:self.playhead = None
        if self.uid!=uid:
            self.cancel_drag()
        self.uid = uid
        if not self.isVisible():
            return
        self.engrave()

    def follow(self,uid,*,reveal=True):
        if self.playhead==uid and self.track_playhead==reveal:return
        previous=self.playhead
        self.playhead=uid
        self.track_playhead=reveal
        if not self.isVisible():return
        if reveal:self.engrave()
        elif previous in self.positions or uid in self.positions:self.update()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.timer.start(55)

    def showEvent(self,event):
        super().showEvent(event)
        self.timer.start(0)

    def release(self):
        self.timer.stop()
        self.cancel_drag()
        self.cache.clear()
        self.systems = []
        self.positions = {}
        self.tk = None
        self.range = None

    def system(self, first, last):
        key = self.score.generation,first,last
        if key in self.cache:
            self.cache.move_to_end(key)
        else:
            if not self.tk:
                self.tk = toolkit()
            self.cache[key] = System(self.tk,self.score.excerpt(first,last))
            if len(self.cache)>8:
                self.cache.popitem(last=False)
        return self.cache[key]

    def engrave(self):
        self.timer.stop()
        n = self.score.notes.get(self.anchor)
        if n is None:
            self.message = '请选择音符或小节'
            self.positions.clear()
            self.range = None
            self.systems = []
            self.update()
            return
        self.message = ''
        count = self.measures
        start = n.bar//count*count
        total = len(self.score.bars)
        end = min(start+count,total)
        key = (self.score.generation,start,end,self.height(),self.width())
        if key!=self.range:
            self.positions.clear()
            self.systems = []
            try:
                primary = self.system(start,end)
                self.systems = [primary]
                # Only add context when both systems can still be read comfortably.
                if self.height()>340 and count>=2 and total>count:
                    other = (start-count,start) if start else (end,min(total,end+count))
                    secondary = self.system(*other)
                    height = primary.box.height()/primary.box.width()+secondary.box.height()/secondary.box.width()
                    if height*max(320,self.width()-75)<(self.height()-42)*1.18:
                        self.systems = [secondary,primary] if start else [primary,secondary]
                self.range = key
            except (ImportError,RuntimeError,AttributeError,TypeError,OSError,ValueError,ET.ParseError) as ex:
                self.message = '未能排版所选小节，请尝试缩小显示范围。'
                self.failed.emit('谱面预览失败。'+str(ex)[:120])
                self.range = None
        self.update()

    def paintEvent(self,event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(),QColor(colors['canvas']))
        if not self.systems:
            p.setPen(QColor(colors['sub']))
            p.drawText(self.rect().adjusted(12,4,-12,-4),Qt.AlignCenter|Qt.TextWordWrap,
                       self.message or '正在排版…')
            p.end()
            return
        edge = min(20,self.height()*.05,self.width()*.035)
        inset = min(16,self.height()*.04)
        gap = 10 if len(self.systems)>1 else 0
        h = self.height()-2*(edge+inset)-gap
        width = self.width()-2*(edge+inset)
        ratios = [s.box.height()/s.box.width() for s in self.systems]
        w = min(width,h/sum(ratios))
        height = w*sum(ratios)+gap
        top = (self.height()-height)/2
        paper = QRectF(edge,top-inset,self.width()-2*edge,height+2*inset)
        p.fillRect(paper.translated(1,2),QColor(0,0,0,23))
        p.fillRect(paper,Qt.white)
        self.positions.clear()
        self.steps.clear()
        for s,ratio in zip(self.systems,ratios):
            target = QRectF((self.width()-w)/2,top,w,w*ratio)
            scale = w/s.box.width()
            for uid,point in s.hits.items():
                self.positions[uid] = target.topLeft()+point*scale
                self.steps[uid] = 90*scale  # half a Verovio staff space
            uid = self.playhead if self.playhead is not None else self.uid
            pos = self.positions.get(uid) if uid in s.hits else None
            if pos:
                radius = max(5,min(19,174*scale))
                p.fillRect(QRectF(pos.x()-radius,top,2*radius,target.height()),QColor(29,116,225,30))
                p.setPen(QPen(QColor(colors['marker']),1))
                p.drawLine(QPointF(pos.x()-radius,top),QPointF(pos.x()-radius,target.bottom()))
            s.renderer.render(p,target)
            if pos:
                p.setPen(QPen(QColor(colors['marker']),max(1.5,radius*.19)))
                p.setBrush(QColor(47,133,246,42))
                p.drawEllipse(pos,radius,radius)
            if not self.track_playhead and self.uid!=uid and self.uid in s.hits:
                # A manual selection is a ring. Only the sounding note has a line.
                r=max(5,min(19,174*scale))
                p.setPen(QPen(QColor(colors['marker']),1.6))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(self.positions[self.uid],r,r)
            top += target.height()+gap
        if self.ghost:
            x,y,_,label=self.ghost
            radius=max(4,min(11,self.steps.get(self.uid,5)))
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(colors['marker']))
            p.drawEllipse(QPointF(x,y),radius*1.25,radius)
            box=QRectF(min(self.width()-57,x+17),max(3,min(self.height()-29,y-13)),52,26)
            p.drawRoundedRect(box,4,4)
            p.setPen(Qt.white)
            p.drawText(box,Qt.AlignCenter,label)
        p.end()

    def near(self, pos):
        hits = [(QPointF.dotProduct(q-pos,q-pos),uid) for uid,q in self.positions.items()]
        if not hits:
            return None
        distance,uid = min(hits)
        return uid if distance<14**2 else None

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            uid = self.near(event.position())
            if uid is not None:
                self.setFocus()
                drag = self.drag_enabled and uid in self.steps and not self.score.notes[uid].rest
                self.picked.emit(uid)
                if drag and self.uid==uid and uid in self.positions:
                    self.drag=(uid,event.position().y(),self.positions[uid],self.steps[uid])
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self,event):
        if self.drag and event.buttons()&Qt.LeftButton:
            self.drag_to(event.position())
            return
        self.setCursor(Qt.PointingHandCursor if self.near(event.position()) is not None else Qt.ArrowCursor)

    def drag_to(self, pos):
        uid,start,center,gap=self.drag
        self.ghost=None
        if self.rect().contains(pos.toPoint()) and uid==self.uid and abs(start-pos.y())>=max(4,gap*.55):
            n=self.score.notes[uid]
            letters='CDEFGAB'
            octave=int(n.elem.findtext('pitch/octave'))
            delta=round((start-pos.y())/max(1,gap))
            add,degree=divmod(letters.index(n.elem.findtext('pitch/step'))+delta,7)
            step=letters[degree]
            accidental=key_alter(self.score.contexts[n.bar].fifths,step)
            midi=(octave+add+1)*12+PC[step]+accidental
            if 21<=midi<=108 and delta:
                label=step+{-1:'♭',0:'',1:'♯'}[accidental]+str(octave+add)
                self.ghost=(center.x(),center.y()-delta*gap,midi,label)
        self.update()

    def cancel_drag(self):
        self.drag=self.ghost=None
        self.update()

    def mouseReleaseEvent(self,event):
        if self.drag and event.button()==Qt.LeftButton:
            self.drag_to(event.position())
            target=self.ghost
            self.cancel_drag()
            if target and self.drag_enabled:
                self.pitch_dragged.emit(self.uid,target[2])
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def wheelEvent(self,event):
        delta = event.angleDelta().y()
        if delta and self.anchor is not None:
            self.turn.emit(-self.measures if delta>0 else self.measures)
            event.accept()
        else:
            super().wheelEvent(event)
