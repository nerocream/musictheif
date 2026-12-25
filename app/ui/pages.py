"""PDF reader with lazy page thumbnails and independent navigation controls."""
from PySide6.QtCore import Qt, QTimer, QEvent, QSize, QRectF, QPointF, Signal
from PySide6.QtGui import QPainter, QPen, QColor
from PySide6.QtWidgets import (QWidget, QScrollArea, QListWidget, QListWidgetItem,
                              QStyledItemDelegate, QStyle, QAbstractItemView,
                              QLabel, QVBoxLayout, QHBoxLayout)
from .common import box, row, tool, label, combo, vertical_rule, MUTED, colors, PositionSpin
from .sheet import document, render_page


PLAYBACK_PAGE=Qt.UserRole+1


class PageDelegate(QStyledItemDelegate):
    def paint(self,p,option,index):
        p.save()
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        rect=QRectF(option.rect)
        selected=option.state & QStyle.State_Selected
        active=option.state & QStyle.State_MouseOver
        playing=index.data(PLAYBACK_PAGE) and not selected
        image=index.data(Qt.UserRole)
        paper=QRectF(0,0,99,140)
        paper.moveCenter(rect.center())
        paper.translate(0,-10)
        p.fillRect(paper,QColor('#ffffff'))
        if image:
            p.drawPixmap(paper,image,QRectF(image.rect()))
        p.setRenderHint(QPainter.Antialiasing)
        border='playback' if playing else 'accent' if selected or active else 'line'
        p.setPen(QPen(QColor(colors[border]),2 if selected or playing else 1))
        pad=4 if selected or playing else 1
        p.drawRoundedRect(paper.adjusted(-pad,-pad,pad,pad),2,2)
        number=QRectF(rect.left(),paper.bottom()+7,rect.width(),22)
        text=str(index.row()+1)
        font=option.font
        font.setBold(bool(selected))
        p.setPen(QColor(colors['accent' if selected else 'sub']))
        p.setFont(font)
        p.drawText(number,Qt.AlignCenter,text)
        p.restore()


class Paper(QLabel):
    """The playhead is an overlay. The displayed and exported PDF stays intact."""
    marker=None
    def paintEvent(self,event):
        super().paintEvent(event)
        if not self.marker:return
        x,y,top,bottom,space=self.marker
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        x,y=x*self.width(),y*self.height()
        top,bottom=top*self.height(),bottom*self.height()
        r=max(4.,space*self.height()*.85)
        p.fillRect(QRectF(x-r,top,2*r,bottom-top),QColor(29,116,225,42))
        p.setPen(QPen(QColor(colors['marker']),1.4))
        p.drawLine(QPointF(x-r,top),QPointF(x-r,bottom))
        if y>=0:
            p.setBrush(QColor(47,133,246,55))
            p.drawEllipse(QPointF(x,y),r,r)
        p.end()


class Pages(QWidget):
    changed=Signal(int,int)
    browsed=Signal(bool)   # Explicit page change, or just panning within a page.
    edit_at=Signal(float,float)
    pointed=Signal(float,float)
    def __init__(self):
        super().__init__()
        self.doc=None
        self.page=0
        self.playback_page=None
        self.zoom=1.
        self.fit_page=False
        self.render_key=None
        self.reset_scroll=True
        self.timer=QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.draw)
        self.queue=QTimer(self)
        self.queue.setInterval(20)
        self.queue.timeout.connect(self.preview)
        self.list=QListWidget()
        self.list.setObjectName('thumbs')
        self.list.setAccessibleName('页面缩略图')
        self.list.setMouseTracking(True)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.thumbnails=PageDelegate(self.list)
        self.list.setItemDelegate(self.thumbnails)
        self.list.setUniformItemSizes(True)
        self.list.currentRowChanged.connect(self.jump)
        self.list.verticalScrollBar().valueChanged.connect(self.schedule_previews)
        self.list.viewport().installEventFilter(self)
        self.back=tool('back','上一页    PgUp',lambda:self.turn(-1))
        self.next=tool('arrow','下一页    PgDn',lambda:self.turn(1))
        self.number=PositionSpin()
        self.number.setRange(1,1)
        self.number.setButtonSymbols(PositionSpin.NoButtons)
        self.number.setFixedSize(46,31)
        self.number.setAlignment(Qt.AlignCenter)
        self.number.setAccessibleName('跳转到指定页')
        self.number.setKeyboardTracking(False)
        self.number.valueChanged.connect(lambda value:self.jump(value-1))
        self.counter=label('/ 1',14,MUTED)
        self.plus=tool('add','放大',lambda:self.scale(.15))
        self.minus=tool('minus','缩小',lambda:self.scale(-.15))
        self.factor=combo([('适合页宽','width'),('整页显示','page'),
                           ('75%',.75),('100%',1.),('125%',1.25),('150%',1.5),('200%',2.)])
        self.factor.setFixedSize(109,31)
        self.factor.setAccessibleName('缩放')
        self.factor.activated.connect(self.pick_scale)
        self.navigation=row(self.back,self.number,self.counter,self.next,vertical_rule(),self.minus,
                            self.factor,self.plus,gap=6)
        self.scroll=QScrollArea()
        self.scroll.setObjectName('viewer')
        self.scroll.setAlignment(Qt.AlignHCenter|Qt.AlignTop)
        self.scroll.setMinimumSize(252,184)
        self.scroll.viewport().setObjectName('canvas')
        self.scroll.viewport().installEventFilter(self)
        for bar in (self.scroll.verticalScrollBar(),self.scroll.horizontalScrollBar()):
            bar.actionTriggered.connect(self.manual_scroll)
        self.paper=QWidget()
        self.paper.setObjectName('canvas')
        self.pic=Paper()
        self.pic.setObjectName('paper')
        self.pic.setAlignment(Qt.AlignCenter)
        self.pic.setAccessibleName('乐谱 PDF')
        self.pic.setToolTip('单击音符试听并定位播放 · 双击进入工作稿编辑')
        self.marker=None
        self.auto_scroll=True
        self.pic.installEventFilter(self)
        self.margin=box(QVBoxLayout,self.paper,0,0)
        self.margin.addWidget(self.pic)
        self.scroll.setWidget(self.paper)
        layout=box(QVBoxLayout,self,0,0)
        layout.addWidget(self.scroll)

    def schedule_previews(self,*args):
        if self.doc and not self.queue.isActive():self.queue.start()

    def preview(self):
        if not self.doc or not self.list.isVisible():
            self.queue.stop()
            return
        first=self.list.indexAt(self.list.viewport().rect().topLeft()).row()
        first=max(0,first)
        for i in range(first,min(len(self.doc),first+self.list.height()//182+3)):
            item=self.list.item(i)
            if item is not None and item.data(Qt.UserRole) is None:
                try:
                    item.setData(Qt.UserRole,render_page(self.doc,i,214))
                except (ValueError,RuntimeError,OSError):
                    item.setData(Qt.UserRole,False)
                return
        self.queue.stop()

    def eventFilter(self,obj,event):
        if obj is self.pic and event.type() in (QEvent.MouseButtonPress,QEvent.MouseButtonDblClick) and event.button()==Qt.LeftButton:
            if self.doc and self.render_key and self.render_key[0]==self.page:
                pos=event.position()
                signal=self.edit_at if event.type()==QEvent.MouseButtonDblClick else self.pointed
                signal.emit(pos.x()/max(1,self.pic.width()),pos.y()/max(1,self.pic.height()))
            return True
        if event.type() in (QEvent.Show,QEvent.Resize) and self.doc is not None:
            if obj is self.scroll.viewport():
                self.timer.start(55)
            else:
                self.schedule_previews()
        return super().eventFilter(obj,event)

    def release(self):
        self.clear_marker()
        self.timer.stop()
        self.queue.stop()
        if self.doc is not None:
            self.doc.close()
            self.doc=None
        self.pic.clear()
        self.list.blockSignals(True)
        self.list.clear()
        self.list.blockSignals(False)
        self.render_key=None

    def load(self,file,keep=False):
        new=document(file)
        self.release()
        self.doc=new
        self.page=min(self.page,len(self.doc)-1) if keep else 0
        self.reset_scroll=not keep
        if not keep:
            self.zoom=1.
            self.fit_page=False
        self.list.blockSignals(True)
        for i in range(len(new)):
            item=QListWidgetItem('第 '+str(i+1)+' 页')
            item.setSizeHint(QSize(114,182))
            self.list.addItem(item)
        self.list.setCurrentRow(self.page)
        self.list.blockSignals(False)
        self.schedule_previews()
        self.number.blockSignals(True)
        self.number.setMaximum(len(new))
        self.number.blockSignals(False)
        self.update_tools()
        self.timer.start(1)

    def update_tools(self):
        self.number.sync_position(self.page+1)
        self.counter.setText('/  '+str(len(self.doc)))
        self.counter.setMinimumWidth(self.counter.sizeHint().width()+4)
        self.next.setEnabled(self.page<len(self.doc)-1)
        self.back.setEnabled(self.page>0)
        self.list.blockSignals(True)
        self.list.setCurrentRow(self.page)
        self.list.blockSignals(False)
        self.list.scrollToItem(self.list.item(self.page))
        self.list.viewport().update()
        self.minus.setEnabled(self.zoom>.45)
        self.plus.setEnabled(self.zoom<2.6)
        if self.fit_page:self.factor.setCurrentIndex(1)
        elif abs(self.zoom-1.)<.005:self.factor.setCurrentIndex(0)
        else:
            self.factor.setPlaceholderText(f'{self.zoom:.0%}')
            self.factor.setCurrentIndex(-1)
        self.changed.emit(self.page+1,len(self.doc))

    def manual_scroll(self):
        bar=self.sender()
        if bar is not None and bar.sliderPosition()==bar.value():return
        self.auto_scroll=False
        self.browsed.emit(False)

    def jump(self,i,*,automatic=False):
        if self.doc is None or not 0<=i<len(self.doc) or self.page==i:return
        self.page=i
        self.pic.marker=None
        self.pic.update()
        self.reset_scroll=True
        self.update_tools()
        self.mark_playback_page()
        if not automatic:
            self.auto_scroll=False
            self.browsed.emit(True)
        self.timer.start(5)

    def turn(self,step):
        self.jump(self.page+step)

    def scale(self,step):
        if not self.doc:return
        if self.fit_page and self.render_key:
            self.zoom=self.render_key[1]/self.fit_width()
        self.fit_page=False
        self.zoom=round(max(.45,min(2.6,self.zoom+step)),2)
        self.update_tools()
        self.timer.start(12)

    def pick_scale(self,i):
        if not self.doc:return
        data=self.factor.itemData(i)
        self.fit_page=data=='page'
        self.zoom=data if isinstance(data,float) else 1.
        self.update_tools()
        self.timer.start(5)

    def fit(self):
        self.pick_scale(0)

    def fit_width(self):
        available=max(204,self.scroll.viewport().width()-32)
        return round(available*.87) if available>=780 else available

    def draw(self):
        if self.doc is None or not self.isVisible():return
        area=self.scroll.viewport()
        page=self.doc[self.page]
        try:
            width,height=page.get_size()
        finally:
            page.close()
        w=round(self.fit_width()*self.zoom)
        if self.fit_page:w=min(self.fit_width(),max(110,round((area.height()-32)*width/height)))
        ratio=self.devicePixelRatioF()
        key=(self.page,w,ratio,self.fit_page)
        bar=self.scroll.verticalScrollBar()
        if key==self.render_key:
            # A quick trip away and back can coalesce into a single draw.
            if self.reset_scroll:
                bar.setValue(0)
                self.reset_scroll=False
                self.reveal_cursor()
            return
        position=0 if self.reset_scroll else bar.value()/max(1,bar.maximum())
        pix=render_page(self.doc,self.page,round(w*max(1.55,ratio)))
        pix=pix.scaledToWidth(round(w*ratio),Qt.SmoothTransformation)
        pix.setDevicePixelRatio(ratio)
        self.pic.setPixmap(pix)
        h=round(w*height/width)
        margin=14 if self.fit_page else 24
        self.margin.setContentsMargins(10,margin,10,margin)
        self.pic.setFixedSize(w,h)
        self.paper.setFixedSize(w+20,h+2*margin)
        bar.setValue(round(position*bar.maximum()))
        self.reset_scroll=False
        self.render_key=key
        self.reveal_cursor()

    def clear_marker(self):
        self.marker=self.pic.marker=None
        self.mark_playback_page()
        self.auto_scroll=True
        self.pic.update()

    def mark_playback_page(self):
        # Only a page change affects the border. Never scroll the list or
        # repaint thumbnails at playhead speed while browsing another page.
        number=self.marker[0] if self.marker else None
        if number==self.page:number=None
        if number==self.playback_page:return
        old,self.playback_page=self.playback_page,number
        for i in (old,number):
            if i is None:continue
            item=self.list.item(i)
            if item is None:continue
            playing=i==number
            item.setData(PLAYBACK_PAGE,playing)
            item.setData(Qt.AccessibleTextRole,item.text()+('，播放位置' if playing else ''))

    def show_cursor(self,number,rect,*,follow=True):
        self.marker=number,rect
        self.auto_scroll=follow
        if follow and self.page!=number:self.jump(number,automatic=True)
        else:
            self.mark_playback_page()
            self.reveal_cursor()

    def reveal_cursor(self):
        if not self.marker or not self.render_key:return
        number,rect=self.marker
        if number!=self.page or number!=self.render_key[0]:
            if self.pic.marker is not None:
                self.pic.marker=None
                self.pic.update()
            return
        self.pic.marker=rect
        self.pic.update()
        if not self.auto_scroll:return
        x,_,top,bottom,_=rect
        m=self.margin.contentsMargins()
        h=self.pic.height()
        y=round((top+bottom)*h/2)+m.top()
        margin=min(round((bottom-top)*h/2)+14,max(20,self.scroll.viewport().height()//2-4))
        self.scroll.ensureVisible(round(x*self.pic.width())+m.left(),y,35,margin)
