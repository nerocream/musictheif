"""Optional controls for a retry. All ordinary jobs use automatic localization."""
from PySide6.QtCore import QRectF,QPointF
from PySide6.QtGui import QImage,QPainter,QPen,QPixmap
from PySide6.QtWidgets import QDoubleSpinBox,QCheckBox

from .common import *


class Corners(QWidget):
    changed=Signal()
    def __init__(self):
        super().__init__()
        self.frame=None
        self.points=[]
        self.setCursor(Qt.CrossCursor)
        self.setMinimumHeight(146)
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding)

    def load(self,frame):
        self.frame=frame
        self.points=[]
        if frame is not None:
            h,w=frame.shape[:2]
            self.image=QImage(frame.data,w,h,frame.strides[0],QImage.Format_BGR888).copy()
        self.update()
        self.changed.emit()

    def bounds(self):
        size=self.image.size().scaled(self.size(),Qt.KeepAspectRatio)
        return QRectF((self.width()-size.width())/2,(self.height()-size.height())/2,
                      size.width(),size.height())

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor(colors['video']))
        if self.frame is not None:
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.setRenderHint(QPainter.Antialiasing)
            area=self.bounds()
            p.drawImage(area,self.image)
            coords=[QPointF(area.x()+x*area.width()/self.image.width(),
                            area.y()+y*area.height()/self.image.height()) for x,y in self.points]
            p.setPen(QPen(QColor('#ffb437'),2.0))
            for a,b in zip(coords,coords[1:]):p.drawLine(a,b)
            if len(coords)==4:p.drawLine(coords[-1],coords[0])
            for pos in coords:p.drawEllipse(pos,4.,4.)
        p.end()

    def mousePressEvent(self,event):
        if event.button()==Qt.RightButton:
            return self.undo()
        if self.frame is None or len(self.points)>=4:return
        area=self.bounds()
        pos=event.position()
        if not area.contains(pos):return
        x=min(self.image.width()-1,round((pos.x()-area.x())*self.image.width()/area.width()))
        y=min(self.image.height()-1,round((pos.y()-area.y())*self.image.height()/area.height()))
        self.points.append([x,y])
        self.update()
        self.changed.emit()

    def undo(self):
        if self.points:
            self.points.pop()
            self.changed.emit()
            self.update()


class Adjust(QDialog):
    def __init__(self,parent,video):
        super().__init__(parent)
        self.video=video
        self.worker=None
        self.options={}
        self.cal=None
        self.setWindowTitle('高级调整 · 另建画面识别版本')
        self.resize(min(1000,self.screen().availableGeometry().width()-70),
                    min(760,self.screen().availableGeometry().height()-65))
        root=box(QVBoxLayout,self,(20,16,20,16),10)
        self.cloud=combo([('按照当前云端设置',None),('仅本地识别',False),('按设置调用，忽略云端缓存','refresh')])
        self.custom=QCheckBox('指定画面偏移')
        self.offset=QDoubleSpinBox()
        self.offset.setRange(-86400,86400)
        self.offset.setDecimals(3)
        self.offset.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.offset.setSingleStep(.04)
        self.offset.setSuffix(' 秒')
        self.offset.setEnabled(False)
        self.custom.toggled.connect(self.offset.setEnabled)
        root.addLayout(row(label('本次重试',18,INK,True),None,self.cloud,self.custom,self.offset))
        root.addWidget(label('偏移量为录像时间减去演奏时间，留空自动同步。忽略缓存后可能再次计费。',13,MUTED,wrap=True))
        root.addWidget(divider())
        self.manual=QCheckBox('手动指定完整 88 键的四角')
        self.second=QDoubleSpinBox()
        self.second.setRange(0,86400)
        self.second.setButtonSymbols(QDoubleSpinBox.NoButtons)
        self.second.setSuffix(' 秒')
        self.second.setValue(3)
        self.second.setSingleStep(.2)
        self.fetch=button('查看这一帧',self.read,'','piano')
        self.back=button('撤回一点',self.undo,'plain','back')
        self.reset=button('重选',self.reset_points,'plain')
        root.addLayout(row(self.manual,None,self.second,self.fetch,self.back,self.reset))
        self.prompt=label('默认自动定位。只有固定机位且完整琴键都在画面内时，才适合手动指定。',13,PRIMARY,wrap=True)
        root.addWidget(self.prompt)
        self.canvas=Corners()
        self.canvas.changed.connect(self.validate)
        root.addWidget(self.canvas,1)
        self.strip=QLabel()
        self.strip.setAlignment(Qt.AlignCenter)
        self.strip.setFixedHeight(78)
        root.addWidget(self.strip)
        self.go=button('另建版本并开始',self.start,'primary','check')
        root.addLayout(row((label('本次重新分析会保留旧版的乐谱和复核记录。',13,MUTED,wrap=True),1),
                           button('取消',self.reject,'plain'),self.go))
        self.manual.toggled.connect(self.validate)
        self.validate()
        self.read()

    def read(self):
        if self.worker:return
        t=self.second.value()
        video=self.video
        def task():
            from vision.video import preview
            return preview(video,t)
        self.fetch.setEnabled(False)
        self.second.setEnabled(False)
        self.timestamp=t
        self.canvas.load(None)
        self.prompt.setText('正在读取本地画面…')
        self.worker=run_async(task,self.loaded)

    def loaded(self,frame,err):
        self.worker=None
        self.second.setEnabled(True)
        self.fetch.setEnabled(True)
        self.canvas.load(frame)
        if err:
            self.prompt.setText('未能取到该帧，请换一个时间。仍可直接重试自动定位。')

    def reset_points(self):self.canvas.load(self.canvas.frame)
    def undo(self):self.canvas.undo()

    def validate(self):
        manual=self.manual.isChecked()
        self.canvas.setEnabled(manual)
        self.canvas.setCursor(Qt.CrossCursor if manual else Qt.ArrowCursor)
        self.cal=None
        self.strip.clear()
        n=len(self.canvas.points)
        self.back.setEnabled(manual and n>0)
        self.reset.setEnabled(manual and n>0)
        self.go.setEnabled(not manual)
        if not manual:
            self.prompt.setText('将自动查找琴键。若两端裁切或有多个机位，请保留自动定位。')
            self.strip.setText('录像可在此预览。选用手动四角后会在下方显示校正图。')
            return
        if n<4:
            pos=['最低音 A0 后沿','最高音 C8 后沿','最高音 C8 前沿','最低音 A0 前沿'][n]
            self.prompt.setText(f'第 {n+1} / 4 点    请点选{pos}。靠手腕的一侧是前沿，右键可撤回。')
            return
        try:
            from vision.calibration import manual_preview
            from vision.keyboard import marked
            frame=self.canvas.frame
            data,corrected=manual_preview(frame,self.canvas.points,self.timestamp)
            pic=marked(corrected)
            pix=QPixmap.fromImage(QImage(pic.data,pic.shape[1],pic.shape[0],pic.strides[0],QImage.Format_BGR888))
            self.strip.setPixmap(pix.scaledToHeight(78,Qt.SmoothTransformation))
            self.cal=data
            self.prompt.setText('已按琴键排列微调四角。请核对下方音名，再开始识别。')
            self.go.setEnabled(True)
        except ValueError as exc:
            self.prompt.setText(str(exc))

    def start(self):
        if self.manual.isChecked() and self.cal is None:return
        self.options=dict(cloud=self.cloud.currentData(),
                          offset=self.offset.value() if self.custom.isChecked() else None,calibration=self.cal)
        self.accept()
