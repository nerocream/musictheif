"""Inspect the saved evidence without decoding the source video or calling a service."""
from PySide6.QtGui import QPainter,QPixmap
from PySide6.QtWidgets import QPlainTextEdit

from .common import *
from fingering.review import pitch_name


def stamp(seconds):
    ticks=round(max(seconds,0)*100)
    return f'{ticks//6000:02d}:{ticks//100%60:02d}.{ticks%100:02d}'


def intervals(frames,visible):
    """Return the complement of the half-open valid ranges on the video clock."""
    duration=frames/max(1,visible.get('fps',25))
    spans=[]
    gaps=[]
    cur=0.
    for a,b in sorted(visible.get('valid_ranges_s',[])):
        a,b=max(cur,a),min(duration,b)
        if a>=b:continue
        if a>cur:gaps.append((cur,a))
        spans.append((a,b))
        cur=b
    if cur<duration:gaps.append((cur,duration))
    return duration,spans,gaps


class TimeBar(QWidget):
    def __init__(self,duration,spans,segments):
        super().__init__()
        self.duration=duration
        self.spans=spans
        self.segments=segments
        self.setMouseTracking(True)
        self.setFixedHeight(16)
        self.setAccessibleName('可用画面时间轴')

    def paintEvent(self,event):
        if not self.duration:return
        p=QPainter(self)
        p.fillRect(self.rect(),QColor(colors['line']))
        scale=self.width()/self.duration
        for a,b in self.spans:
            p.fillRect(round(a*scale),0,max(1,round(b*scale)-round(a*scale)),self.height(),QColor(colors['primary']))
        for segment in self.segments[1:]:
            p.fillRect(round(segment['start_s']*scale),0,2,self.height(),QColor('#fff'))
        p.end()

    def mouseMoveEvent(self,event):
        from PySide6.QtWidgets import QToolTip
        t=self.duration*event.position().x()/max(self.width(),1)
        desc='有可用画面' if any(a<=t<b for a,b in self.spans) else '未覆盖'
        QToolTip.showText(event.globalPosition().toPoint(),stamp(t)+'  ·  '+desc,self)


def pitches(cal,field):
    a,b=cal.get(field) or (21,108)
    return pitch_name(a)+' – '+pitch_name(b)


class Coverage(QDialog):
    def __init__(self,parent,folder,vision):
        super().__init__(parent)
        self.setWindowTitle('键盘定位与画面覆盖')
        self.setMinimumWidth(560)
        width=min(1000,max(580,parent.width()-40),self.screen().availableGeometry().width()-75)
        self.resize(width,min(620,self.screen().availableGeometry().height()-65))
        layout=box(QVBoxLayout,self,(22,18,22,16),10)
        cal=load_json(folder/'vision/calibration.json',{}) or {}
        visible=load_json(folder/'vision/visibility.json',{}) or {}
        segments=cal.get('segments') or [cal]
        head='键盘定位  ·  '+pitches(cal,'white_range')
        if len(segments)>1:head=f'键盘定位  ·  {len(segments)} 段机位'
        layout.addWidget(label(head,19,INK,True))
        img=QLabel()
        img.setAlignment(Qt.AlignCenter)
        pix=QPixmap(str(folder/'vision/keyboard.jpg'))
        if not pix.isNull():
            img.setPixmap(pix.scaledToWidth(width-48,Qt.SmoothTransformation))
            layout.addWidget(img)
        layout.addWidget(label('绿色刻度标示音名。两侧补黑的部分位于画面外。裁切处会额外排除边界键。',13,MUTED,wrap=True))
        self.notes=QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setMinimumHeight(72)
        lines=[]
        if vision.get('frames') and 'valid_ranges_s' in visible:
            duration,spans,gaps=intervals(vision['frames'],visible)
            seen=sum(b-a for a,b in spans)
            rate=seen/max(duration,1e-8)
            layout.addLayout(row(label(f'可用画面  {rate:.1%}',15,PRIMARY,True),None,
               label(f'共 {duration:.2f} 秒    ·    灰色表示未覆盖时间',13,MUTED)))
            layout.addWidget(TimeBar(duration,spans,segments))
            for i,segment in enumerate(segments):
                t=segment.get('start_s',0)
                end=segments[i+1]['start_s'] if i+1<len(segments) else duration
                lines.append(f'第 {i+1} 段    {stamp(t)} – {stamp(end)}    可分析的键域  '+pitches(segment,'visible_midi'))
            if gaps:
                lines+=['',f'以下 {len(gaps)} 段无可用画面，保留原谱音符']
                lines.extend(f'{stamp(a)} – {stamp(b)}    共 {b-a:.2f} 秒' for a,b in gaps)
            else:
                lines+=['','整段录像均检测到可用键盘。']
            sync=vision.get('alignment') or {}
            if 'median_error_ms' in sync:
                lines+=['',f"同音高匹配 {sync['matched']} 次，起音时间误差中位数 {sync['median_error_ms']:.2f} 毫秒。"]
            hands=vision.get('mediapipe') or {}
            if hands.get('status')=='ready':
                lines+=['','MediaPipe · 严格复核',
                        f"双窗口与指尖一致，新增 {hands.get('mapped_added',0)} 处指法候选。"
                        f"另有 {hands.get('deferred',0)} 处冲突留空，可在编辑与复核中筛选「指法冲突」。"]
            lines+=['可用画面比例仅反映时间覆盖。手部遮挡或置信度不足时，指法仍会留空。']
        else:
            lines.append(vision.get('reason') or '当前版本未记录画面时间段，可用「只重试画面识别」重新分析。')
        self.notes.setPlainText('\n'.join(lines))
        layout.addWidget(self.notes,1)
        layout.addLayout(row(None,button('关闭',self.accept,'primary')))
