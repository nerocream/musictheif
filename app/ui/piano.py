"""On-screen keyboard shared by printed scores and the editable working copy."""
from PySide6.QtCore import Qt, QRectF, QPointF, Signal
from PySide6.QtGui import QPainter,QColor,QPen
from PySide6.QtWidgets import QMenu, QCheckBox
from .common import *
from fingering.review import pitch_name

RANGES = {25:48,49:36,61:36,88:21,128:0}
DEFAULTS = dict(count=88,zoom=1.,labels='c',preview=True,whole_chord=False,dynamics=False,duration=350)
DURATIONS = (150,250,350,500,750,1000)


def preferences(prefs):
    values = prefs.get('piano')
    settings = DEFAULTS.copy()
    if not isinstance(values,dict):return settings
    for key,value in values.items():
        if key in ('preview','whole_chord','dynamics','visible') and type(value) is bool:
            settings[key]=value
        elif key=='zoom' and type(value) in (float,int) and 1.<=value<=4.:
            settings[key]=float(value)
        elif key=='duration' and type(value) is int and value in DURATIONS:
            settings[key]=value
        elif key=='count' and type(value) is int and value in RANGES:
            settings[key]=value
        elif key=='labels' and value in ('none','c','all'):
            settings[key]=value
    return settings


class KeyGuide(QWidget):
    pressed=Signal(int,bool)
    released=Signal()
    rescaled=Signal(float)
    def __init__(self):
        super().__init__()
        self.note=self.hover=self.down=None
        self.sounding=None
        self.written=''
        self.regions=[]
        self.count=0
        self.zoom=1.
        self.pan=.5
        self.audition_only=True
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(48)
        self.setAccessibleName('钢琴键盘')
        self.configure(DEFAULTS)

    def configure(self,prefs):
        changed=self.count!=prefs['count']
        if changed:
            self.count=prefs['count']
            self.first=RANGES[self.count]
            self.pan=.5
        self.zoom=prefs['zoom']
        self.labels=prefs['labels']
        if changed:self.follow(self.note)
        self.update()

    def whites(self):
        return [k for k in range(self.first,self.first+self.count) if k%12 in (0,2,4,5,7,9,11)]

    def geometry_of_keys(self):
        keys=self.whites()
        w=min(74,(max(1,self.width()-2))/len(keys))*self.zoom
        excess=len(keys)*w-self.width()+2
        return keys,w,-excess*(self.pan if excess>0 else .5)

    def follow(self,pitch):
        if pitch is None:return
        if self.count<88 and not self.first<=pitch<self.first+self.count:
            # Only transpose complete, C-to-C keyboards by whole octaves.
            low=round((pitch-self.count//2)/12)*12
            self.first=max(0,min(120-(self.count-1),low))
        keys,w,x=self.geometry_of_keys()
        if pitch<keys[0] or pitch>keys[-1] or w*len(keys)<=self.width()-2:return
        i=next(i for i,k in enumerate(keys) if k>=pitch)
        center=(i+.5*(pitch==keys[i]))*w
        if not w*.4<=center+x<=self.width()-w*.4:
            self.pan=max(0.,min(1.,(center-self.width()/2)/(len(keys)*w-self.width()+2)))

    def highlight(self,note,written=''):
        changed=note!=self.note
        self.note=note
        self.written=written or (pitch_name(note) if note is not None else '')
        if changed:self.follow(note)
        self.setAccessibleName('钢琴键盘'+(' · '+self.written if self.written else ''))
        self.update()

    def playing(self,pitches=None):
        value=frozenset(pitches) if pitches is not None else None
        if self.sounding==value:return
        self.sounding=value
        if value:self.follow(max(value))
        self.update()

    def at(self,point):
        pos=point-QPointF(1,1)
        return next((k for k,rect in reversed(self.regions) if rect.contains(pos)),None)

    def mouseMoveEvent(self,event):
        key=self.at(event.position())
        if key!=self.hover:
            self.hover=key
            if self.audition_only and self.down is not None and key is not None and key!=self.down:
                self.down=key
                self.pressed.emit(key,False)
            self.update()

    def leaveEvent(self,event):
        self.hover=None
        self.update()

    def mousePressEvent(self,event):
        key=self.at(event.position())
        if key is not None and event.button()==Qt.LeftButton:
            self.down=key
            self.pressed.emit(key,bool(event.modifiers()&Qt.ShiftModifier))
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self,event):
        self.mousePressEvent(event)

    def lift(self):
        if self.down is not None:
            self.down=None
            self.released.emit()
            self.update()

    def mouseReleaseEvent(self,event):
        if event.button()==Qt.LeftButton:self.lift()
        else:super().mouseReleaseEvent(event)

    def hideEvent(self,event):
        self.lift()
        super().hideEvent(event)

    def wheelEvent(self,event):
        delta=event.angleDelta().y() or event.angleDelta().x()
        keys,w,x=self.geometry_of_keys()
        width=self.width()-2
        if event.modifiers()&Qt.ControlModifier:
            old=self.zoom
            self.zoom=max(1.,min(4.,round(old*1.15**(delta/120),3)))
            cursor=event.position().x()-1
            left=(cursor-x)*self.zoom/old-cursor
            excess=len(keys)*w*self.zoom/old-width
            self.pan=max(0.,min(1.,left/excess)) if excess>0 else .5
            self.rescaled.emit(self.zoom)
        elif w*len(keys)>width:
            self.pan=max(0.,min(1.,self.pan-delta/120*3*w/(len(keys)*w-width)))
        else:
            event.ignore()
            return
        self.hover=None
        self.update()
        event.accept()

    def paintEvent(self,event):
        keys,w,left=self.geometry_of_keys()
        self.regions=[]
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(1,1)
        h=self.height()-2
        active=self.sounding if self.sounding is not None else {self.note}
        def draw(k,rect,black=False):
            self.regions.append((k,rect))
            if rect.right()<0 or rect.left()>self.width():return
            selected=k in active or self.down==k
            fill=('#104e9c' if self.down==k else colors['key']) if selected else (
                ('#335785' if black else '#d2e6ff') if self.hover==k else '#16191f' if black else '#ffffff')
            p.setPen(Qt.NoPen if black else QPen(QColor(colors['keyLine']),.85))
            p.setBrush(QColor(fill))
            p.drawRoundedRect(rect,1.7,1.7)
            show=self.labels=='all' or (self.labels=='c' and k%12==0)
            if not (selected or self.hover==k or show):return
            text=self.written if k==self.note and self.written else pitch_name(k)
            font=p.font()
            font.setPixelSize(max(9,min(13,int(rect.width()*.72))))
            p.setFont(font)
            if p.fontMetrics().horizontalAdvance(text)<rect.width()+.6:
                p.setPen(Qt.white if selected or black else QColor(colors['keyInk']))
                p.drawText(QRectF(rect.left()-1,rect.bottom()-19,rect.width()+2,17),Qt.AlignCenter,text)
            elif selected:
                p.setPen(Qt.NoPen)
                p.setBrush(Qt.white)
                p.drawEllipse(QPointF(rect.center().x(),rect.bottom()-7),2.,2.)
        for i,k in enumerate(keys):
            draw(k,QRectF(left+i*w,0,w,h))
        for i,k in enumerate(keys[:-1]):
            if keys[i+1]-k!=2:continue
            x=left+(i+1+{1:-.09,3:.09,6:-.14,8:0.,10:.14}[(k+1)%12])*w
            draw(k+1,QRectF(x-.31*w,0,.62*w,h*.59),True)
        p.end()


class KeyboardDock(QFrame):
    """Compact piano surface. In the reader every key is always safe to play."""
    def __init__(self,transport,editor=False):
        super().__init__()
        self.setObjectName('keyFrame')
        self.transport=transport
        self.editor=editor
        keys=box(QVBoxLayout,self,0,0)
        self.top,kt=card((14,0,12,0),8,'top',True)
        self.name=label('钢琴键盘',13,INK,True)
        self.count=button('',self.range_menu,'tool')
        self.count.setToolTip('选择琴键数量')
        self.sound=button('',transport.open_sounds,'tool','wave')
        self.sound.setAccessibleName('导入或切换钢琴音源')
        self.preview=QCheckBox('仅试听')
        self.preview.setToolTip('开启后，点击或划过琴键只试听，保留工作稿')
        self.hint=ElidedLabel(12,False)
        self.hint.setProperty('tone',MUTED)
        self.hint.setText('点击或划过琴键试听')
        self.options=tool('options','钢琴键盘与试听设置',self.settings_menu)
        self.close_button=tool('close','收起钢琴键盘    P',transport.keyboard_toggle.click)
        self.reset=button('100%',lambda:self.transport.option('zoom',1.),'tool')
        self.reset.setToolTip('还原键宽    Ctrl + 滚轮缩放，滚轮平移')
        self.reset.setFixedWidth(62)
        for b in (self.count,self.sound,self.preview,self.options,self.close_button,self.reset):
            b.setFixedHeight(28)
        for w in (self.name,self.count,self.sound,self.preview):kt.addWidget(w)
        self.preview.setVisible(editor)
        kt.addWidget(self.hint,1)
        for w in (self.reset,self.options,self.close_button):kt.addWidget(w)
        keys.addWidget(self.top)
        self.keys=KeyGuide()
        self.keys.released.connect(transport.player.release)
        self.keys.rescaled.connect(self.save_zoom)
        self.keys.setContextMenuPolicy(Qt.CustomContextMenu)
        self.keys.customContextMenuRequested.connect(lambda pos:self.settings_menu(self.keys.mapToGlobal(pos)))
        self.pad=box(QVBoxLayout,pad=(18,10,18,10),gap=0)
        self.pad.addWidget(self.keys)
        keys.addLayout(self.pad)
        transport.preferences_changed.connect(self.sync)
        self.sync()
        self.fit(700)

    def fit(self,height):
        compact=height<670
        self.setFixedHeight(max(96,min(198,height-440,round(height*.24))))
        self.top.setFixedHeight(31 if compact else 37)
        pad=5 if compact else 10
        self.pad.setContentsMargins(16,pad,16,pad)
        self.keys.setMinimumHeight(48 if compact else 64)

    def save_zoom(self,zoom):
        self.transport.option('zoom',zoom,save_later=True)

    def sync(self):
        values=self.transport.options
        self.count.setText(str(values['count'])+' 键  ▾')
        preset=self.transport.preset.name
        short=self.sound.fontMetrics().elidedText(preset,Qt.ElideRight,138)
        self.sound.setText('  音源 · '+short.replace('&','&&'))
        self.sound.setToolTip(f'{self.transport.source.name} · {preset}\n导入、试听或切换钢琴音源')
        self.reset.setText(f"{values['zoom']:.0%}")
        self.reset.setVisible(values['zoom']!=1.)
        self.keys.configure(values)

    def choices(self,menu,key,items):
        for title,value in items:
            action=menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(value==self.transport.options[key])
            action.triggered.connect(lambda checked=False,v=value:self.transport.option(key,v))

    def populate(self,menu,ranges_only=False):
        ranges=menu if ranges_only else menu.addMenu('琴键数量')
        self.choices(ranges,'count',[(str(k)+' 键'+{88:'（钢琴）',128:'（完整 MIDI）'}.get(k,''),
                                      k) for k in RANGES])
        if ranges_only:return
        menu.addAction('钢琴音源…',lambda:self.transport.open_sounds())
        self.choices(menu.addMenu('显示音名'),'labels',[('仅 C','c'),('全部','all'),('隐藏','none')])
        size=menu.addMenu('琴键宽度')
        self.choices(size,'zoom',[(f'{z:.0%}',z) for z in (1.,1.25,1.5,2.,3.,4.)])
        menu.addSeparator()
        for key,title in [('preview','选中或修改音符时试听'),('whole_chord','同时试听整个和弦'),
                          ('dynamics','按谱面力度试听')]:
            action=menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(self.transport.options[key])
            action.setEnabled(key=='preview' or self.transport.options['preview'])
            action.triggered.connect(lambda checked,k=key:self.transport.option(k,checked))
        self.choices(menu.addMenu('音符试听时长'),'duration',[(f'{v} 毫秒',v) for v in DURATIONS])
        menu.addSeparator()
        menu.addAction('恢复键盘默认设置',self.transport.reset_options)

    def range_menu(self):
        menu=QMenu(self)
        self.populate(menu,True)
        menu.exec(self.count.mapToGlobal(self.count.rect().bottomLeft()))
        menu.deleteLater()

    def settings_menu(self,pos=None):
        menu=QMenu(self)
        self.populate(menu)
        menu.exec(pos or self.options.mapToGlobal(self.options.rect().bottomLeft()))
        menu.deleteLater()
