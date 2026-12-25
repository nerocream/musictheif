"""Local calibration of a fixed virtual keyboard. No model or network in the UI."""
from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QPainter,QPen,QImage
from PySide6.QtWidgets import QCheckBox,QDoubleSpinBox

from .common import *


class Guides(QWidget):
    changed=Signal()

    def __init__(self):
        super().__init__()
        self.image=None
        self.board=None
        self.guides=dict(left=0.,right=1.,line=.78)
        self.active=None
        self.setMinimumHeight(172)
        self.setMouseTracking(True)
        self.setAccessibleName('拖动触键线与键盘左右边界')

    def bounds(self):
        size=self.image.size().scaled(self.width()-12,self.height()-12,Qt.KeepAspectRatio)
        return QRectF((self.width()-size.width())/2,(self.height()-size.height())/2,
                      size.width(),size.height())

    def load(self,frame):
        h,w=frame.shape[:2]
        self.image=QImage(frame.data,w,h,frame.strides[0],QImage.Format_BGR888).copy()
        self.update()

    def coords(self):
        area=self.bounds()
        return (area.left()+self.guides['left']*area.width(),
                area.left()+self.guides['right']*area.width(),
                area.top()+self.guides['line']*area.height())

    def target(self,pos):
        a,b,y=self.coords()
        if abs(pos.x()-a)<12:return 'left'
        if abs(pos.x()-b)<12:return 'right'
        return 'line'

    def mousePressEvent(self,event):
        if self.image and event.button()==Qt.LeftButton:
            self.active=self.target(event.position())
            self.mouseMoveEvent(event)

    def mouseReleaseEvent(self,event):
        self.active=None

    def mouseMoveEvent(self,event):
        if not self.image:return
        p=event.position()
        field=self.active or self.target(p)
        self.setCursor(Qt.SizeVerCursor if field=='line' else Qt.SizeHorCursor)
        if not self.active:return
        area=self.bounds()
        x=(p.x()-area.left())/area.width()
        y=(p.y()-area.top())/area.height()
        if field=='line':self.guides[field]=min(.99,max(.05,y))
        if field=='left':self.guides[field]=max(0.,min(x,self.guides['right']-.12))
        if field=='right':self.guides[field]=min(1.,max(x,self.guides['left']+.12))
        self.changed.emit()

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor(colors['video']))
        if self.image:
            area=self.bounds()
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.drawImage(area,self.image)
            a,b,y=self.coords()
            ink=QColor('#ffbd56')
            p.setPen(QPen(ink,1.5))
            for x in (a,b):
                p.drawLine(QPointF(x,area.top()),QPointF(x,area.bottom()))
            p.drawLine(QPointF(a,y),QPointF(b,y))
            p.setBrush(ink)
            for x in (a,b,(a+b)/2):p.drawEllipse(QPointF(x,y),4.,4.)
            if self.board:
                from fingering.review import pitch_name
                for pos,rel in self.board.lanes():
                    midi=self.board.origin+self.board.sign*rel
                    x=area.left()+pos*area.width()/self.board.width
                    p.setPen(QPen(ink,1))
                    p.drawLine(QPointF(x,y-5),QPointF(x,y))
                    if midi%12 or not 21<=midi<=108:continue
                    label=QRectF(x-14,y-29,28,21)
                    p.fillRect(label,QColor(13,19,27,213))
                    p.setPen(QColor('white'))
                    p.drawText(label,Qt.AlignCenter,pitch_name(midi))
        p.end()


class Calibration(QDialog):
    def __init__(self,parent,video):
        super().__init__(parent)
        from fingering.review import pitch_name
        self.video=video
        self.worker=None
        self.settings=None
        self.setWindowTitle('校准音条')
        self.resize(min(1020,self.screen().availableGeometry().width()-64),
                    min(740,self.screen().availableGeometry().height()-64))
        root=box(QVBoxLayout,self,(20,16,20,16),12)
        self.time=QDoubleSpinBox()
        self.time.setRange(0,86400)
        self.time.setSuffix(' 秒')
        self.time.setSingleStep(.2)
        self.time.setValue(3)
        self.fetch=button('查看这一帧',self.read)
        self.reset=button('自动定位',self.reset_guides,'plain','refresh')
        root.addLayout(row(label('键盘范围与触键线',19,INK,True),None,self.time,self.fetch,self.reset))
        root.addWidget(label('拖动两侧竖线贴合最外侧白键的边缘，横线对准音条落到琴键的位置。',13,MUTED,wrap=True))
        self.view=Guides()
        root.addWidget(self.view,1)
        self.view.changed.connect(self.validate)
        items=[(pitch_name(i),i) for i in range(21,109) if i%12 in (0,2,4,5,7,9,11)]
        self.low=combo(items)
        self.high=combo(items)
        self.high.setCurrentIndex(len(items)-1)
        self.mirror=QCheckBox('镜像键盘')
        self.physical=QCheckBox('黑键按实琴偏移')
        root.addLayout(row(label('最低白键',13),self.low,label('最高白键',13),self.high,
                           self.mirror,self.physical,None,gap=12))
        for box_ in (self.low,self.high):
            box_.currentIndexChanged.connect(self.validate)
        for check in (self.mirror,self.physical):
            check.toggled.connect(self.validate)
        self.note=label('',13,MUTED,wrap=True)
        self.go=button('开始制谱',self.accept,'primary','check')
        root.addLayout(row((self.note,1),button('取消',self.reject,'plain'),self.go))
        self.read()

    def read(self):
        if self.worker:return
        t=self.time.value()
        video=self.video
        def task():
            from vision.video import preview,media_info
            from waterfall.geometry import locate
            from engine import executable
            import cv2
            binary=executable('ffmpeg')
            length=media_info(video,binary)['duration_s']
            seconds=min(t,length*.65) if length and t>=length else t
            image=preview(video,seconds,binary)
            h,w=image.shape[:2]
            scale=min(1.,1280/w,1080/h)
            if scale<1:
                image=cv2.resize(image,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA)
            return image,locate(image),seconds
        self.note.setText('正在读取视频画面…')
        for item in (self.fetch,self.time,self.reset,self.go):item.setEnabled(False)
        self.worker=run_async(task,self.loaded)

    def loaded(self,result,error):
        self.worker=None
        for item in (self.fetch,self.time):item.setEnabled(True)
        if error:
            self.note.setText('无法读取该帧，请换一个时间。')
            return
        image,self.detected,seconds=result
        first=self.view.image is None
        self.time.setValue(seconds)
        self.view.load(image)
        self.reset.setEnabled(bool(self.detected))
        if first and self.detected:self.reset_guides()
        else:self.validate()

    def reset_guides(self):
        board=self.detected
        self.view.guides=dict(left=board.left/board.width,right=board.right/board.width,
                              line=board.line/board.height)
        if board.origin is not None:
            self.low.setCurrentIndex(0)
            self.high.setCurrentIndex(self.high.count()-1)
            self.mirror.setChecked(board.sign<0)
        self.physical.setChecked(bool(board.physical))
        self.validate()

    def validate(self):
        if self.view.image is None or self.worker:return
        from waterfall.geometry import manual_board
        self.settings=dict(self.view.guides,low=self.low.currentData(),high=self.high.currentData(),
                           mirror=self.mirror.isChecked(),physical=self.physical.isChecked())
        try:
            self.view.board=manual_board((self.view.image.width(),self.view.image.height()),self.settings)
            n=len(self.view.board.lanes())
            self.note.setText(f'共 {n} 个琴键，请核对 C 音标记。本次设置仅对这份视频生效。')
            self.go.setEnabled(True)
        except ValueError as exc:
            self.view.board=None
            self.note.setText(str(exc))
            self.go.setEnabled(False)
        self.view.update()


def calibrate(window,video):
    dlg=Calibration(window,video)
    if dlg.exec()==QDialog.Accepted and dlg.settings:
        window.submit([str(video)],waterfall=True,bar_calibration=dlg.settings,reuse=False)
