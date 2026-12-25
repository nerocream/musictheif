"""Import, library, and contextual startup guidance."""
import os
from PySide6.QtWidgets import (QFileDialog,QTableWidget,QSizePolicy,QHeaderView,QAbstractItemView,
    QCheckBox,QDialog,QLineEdit,QTabWidget,QFormLayout,QDoubleSpinBox,QGridLayout)
from PySide6.QtCore import Qt,Signal
from .common import *
from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter,QPen,QKeySequence,QShortcut
from PySide6.QtWidgets import QMenu
from .sheet import thumbnail
from .jobs import table,set_cell,describe,local_engine
from .api import readiness
from pipeline import MEDIA,MIDI,XML,VIDEO,PDF
from links import parse,URL

ALL_TYPES=MEDIA|MIDI|XML|PDF
def pattern(files):
    return ' '.join('*'+ext for ext in sorted(files))

def file_filter():
    return ('支持的文件 ('+pattern(ALL_TYPES)+');;演奏视频 ('+pattern(VIDEO)+');;录音 ('+
            pattern(MEDIA-VIDEO)+');;演奏 MIDI ('+pattern(MIDI)+');;钢琴谱 PDF (*.pdf);;MusicXML ('+pattern(XML)+')')

def open_task(w):
    path=QFileDialog.getOpenFileName(w,'从原来的结果目录选择 run.json',str(w.jobs.output),'扒谱项目 (run.json)')[0]
    if path:w.open_score(Path(path).parent,remember=True)

def project_header(report):
    # Lists and covers need a few labels, never the full analysis or event log.
    data=load_json(report)
    if not isinstance(data,dict) or not isinstance(data.get('score'),dict) or not data['score']:
        return None
    # Older or interrupted runs may contain null timestamps and plain flags
    # instead of nested reports. Keep one bad entry out of sort/search keys.
    header={k:data[k] for k in ('title','source','started','mode') if isinstance(data.get(k),str)}
    for k in ('fingering','visual_only','sheet_only'):
        if isinstance(data.get(k),bool):header[k]=data[k]
    if isinstance(data.get('scorevideo'),dict) and data['scorevideo'].get('score'):
        header['scorevideo']={'score':True}
    if isinstance(data.get('waterfall'),dict) and data['waterfall'].get('events'):
        header['waterfall']={'events':True}
    header['vision']=bool(data.get('vision'))
    bars=data['score'].get('bars')
    header['score']={'bars':bars if isinstance(bars,(int,str)) else '—'}
    for key,fields in (('feedback',('status',)),('origin',('url','site'))):
        if isinstance(data.get(key),dict) and data[key]:
            header[key]={k:data[key][k] for k in fields if isinstance(data[key].get(k),str)}
    return header


def projects(win):
    """Read the live directory once per visit and keep only compact report headers."""
    old=getattr(win,'_library_headers',{})
    fresh={}
    found={}
    root=win.jobs.output
    imports=win.prefs.get('imports')
    locations=list(root.glob('*/*'))
    if isinstance(imports,list):
        locations.extend(Path(x) for x in imports if isinstance(x,str) and x and '\0' not in x)
    wanted={'run.json','score.pdf','fingering_draft.pdf','confirmed','revisions'}
    for folder in dict.fromkeys(locations):
        try:
            with os.scandir(folder) as scan:
                entries={e.name.casefold():e for e in scan if e.name.casefold() in wanted}
            if not ('run.json' in entries and 'score.pdf' in entries and entries['score.pdf'].is_file()):
                continue
            report=folder/'run.json'
            stat=entries['run.json'].stat()
            key=(stat.st_mtime_ns,stat.st_size,stat.st_ctime_ns,stat.st_ino)
            stamp,header=old.get(folder,(None,None))
            if key!=stamp:
                header=project_header(report)
            if header is None:continue
            fresh[folder]=(key,header)
            # A draft or revision can change without a write to run.json.
            # These flags and the cover choice expire on every refresh.
            found[folder]=dict(header,_draft='fingering_draft.pdf' in entries
                               and entries['fingering_draft.pdf'].is_file(),
                               _revision_dir='revisions' in entries,_confirmed_dir='confirmed' in entries)
        except OSError:
            continue
    win._library_headers=fresh
    return sorted(found.items(),key=lambda x:x[1].get('started',''),reverse=True)


def remove_caption(win,folder):
    return '删除乐谱' if folder.parent.parent==win.jobs.output else '移出列表'


def removal_menu(table, win, entries, point):
    index=table.indexAt(point)
    if not index.isValid() or index.row()>=len(entries):
        return
    table.selectRow(index.row())
    folder=entries[index.row()][0]
    menu=QMenu(table)
    view=menu.addAction('查看乐谱')
    show=menu.addAction('打开结果目录')
    menu.addSeparator()
    delete=menu.addAction(remove_caption(win,folder))
    action=menu.exec(table.viewport().mapToGlobal(point))
    if action==view:win.open_score(folder)
    elif action==show:open_file(folder,table)
    elif action==delete:win.remove_score(folder)
    menu.deleteLater()


def library_actions(table,win,entries):
    table.setFocusPolicy(Qt.StrongFocus)
    table.setContextMenuPolicy(Qt.CustomContextMenu)
    table.customContextMenuRequested.connect(lambda p:removal_menu(table,win,entries(),p))
    def remove_selected():
        row=table.currentRow()
        if 0<=row<len(entries()):
            win.remove_score(entries()[row][0])
    shortcut=QShortcut(QKeySequence(Qt.Key_Delete),table,activated=remove_selected)
    shortcut.setContext(Qt.WidgetShortcut)


def project_display(folder,data):
    if '_display' in data:
        return data['_display']
    confirmed=None
    if data.get('_confirmed_dir',True):
        confirmed=max((folder/'confirmed').glob('*/fingering.pdf'),default=None)
    draft=data['_draft'] if '_draft' in data else (folder/'fingering_draft.pdf').is_file()
    cover=confirmed or folder/('fingering_draft.pdf' if draft else 'score.pdf')
    if data.get('_revision_dir',True) and any((folder/'revisions').glob('*/result.json')):
        edition='修订版'
    elif confirmed:
        edition='已确认'
    elif draft:
        edition='指法候选'
    elif (data.get('feedback') or {}).get('status')=='improved' and (folder/'feedback/score.pdf').is_file():
        edition='回放优化版'
    else:
        edition='原稿'
    if '_draft' in data:
        data['_display']=(edition,cover)
    return edition,cover


def fill_scores(table,items):
    """Update changed rows only. Opening a score always reads the full project anew."""
    previous=getattr(table,'_rows',())
    rows=[(m.get('title','乐谱'),origin_of(m),project_display(f,m)[0],m['score'].get('bars','—'),date_of(m))
          for f,m in items]
    if previous==rows:return
    table.setRowCount(len(rows))
    for i,values in enumerate(rows):
        if i<len(previous) and previous[i]==values:continue
        title,source,version,bars,date=values
        set_cell(table,i,0,title,ico='music')
        set_cell(table,i,1,source,MUTED)
        set_cell(table,i,2,version,PRIMARY)
        set_cell(table,i,3,bars)
        set_cell(table,i,4,date,MUTED)
    table._rows=rows


def origin_of(data):
    if data.get('mode')=='pdf':return 'PDF 乐谱'
    if data.get('sheet_only'):return '画面识谱 · 无演奏音轨'
    if (data.get('scorevideo') or {}).get('score'):return '视频五线谱'
    if data.get('visual_only'):return '瀑布流 · 无原声'
    if (data.get('waterfall') or {}).get('events'):return '瀑布流视频'
    origin=data.get('origin',{})
    if origin:return origin.get('site','视频链接')
    if data.get('vision') or 'fingering' in data:return '演奏视频'
    return {'midi':'MIDI','musicxml':'MusicXML','media':'音频'}.get(data.get('mode'),'本地文件')

def date_of(data):
    return data.get('started','')[:16].replace('T',' ')

class ImportOptions(QDialog):
    def __init__(self,window):
        super().__init__(window)
        self.setWindowTitle('导入与识别选项')
        self.resize(580,560)
        root=box(QVBoxLayout,self,22,14)
        root.addLayout(header('导入与识别','日常使用保持自动即可。这里的设置对新任务生效。'))
        panel,body=card(17,10)
        self.device=combo([('自动选择','auto'),('NVIDIA 显卡','cuda'),('仅 CPU','cpu')])
        if local_engine()==ROOT/'runtime/python.exe':
            self.device.removeItem(1)
            self.device.setItemText(0,'自动选择 · CPU')
        self.device.setCurrentIndex(max(0,self.device.findData(window.prefs.get('device','auto'))))
        body.addLayout(row(label('计算设备',14,INK,True),None,self.device))
        self.bars=QCheckBox('自动识别瀑布流')
        self.bars.setChecked(window.prefs.get('waterfall',True))
        self.sheet=QCheckBox('识别画面五线谱')
        self.sheet.setChecked(window.prefs.get('sheet',True))
        self.vision=QCheckBox('识别指法')
        self.vision.setChecked(window.prefs.get('vision',True))
        body.addLayout(row(self.sheet,self.bars,self.vision,None))
        body.addWidget(label('视频三项均关闭时只取音轨。PDF 始终在本机识谱，开启指法后会检查谱上数字。',13,MUTED,wrap=True))
        self.compare=QCheckBox('精细复核音符与指法')
        self.compare.setChecked(window.prefs.get('compare',True))
        body.addWidget(self.compare)
        body.addWidget(label('复听音符并检查节奏。勾选指法时，MediaPipe 会在本机核对指尖，冲突处留空。',13,MUTED,wrap=True))
        self.feedback=QCheckBox('对照原音与乐谱回放，有改善时另存优化版')
        self.feedback.setChecked(window.prefs.get('feedback',True))
        self.feedback.setEnabled(self.compare.isChecked())
        self.compare.toggled.connect(self.feedback.setEnabled)
        self.feedback.setToolTip('仅用于有演奏录音的音频或视频。用内置钢琴对照原音，核对音符、松键和力度。最多三轮，通过后另存，保留原稿。')
        body.addWidget(self.feedback)
        self.reuse=QCheckBox('相同素材与设置通过校验后，直接打开已有乐谱')
        self.reuse.setChecked(window.prefs.get('reuse',True))
        self.reuse.setToolTip('保留已有编辑。取消勾选会另建任务并重新分析。云端复核任务始终重新检查。')
        body.addWidget(self.reuse)
        self.symbols=QCheckBox('使用已配置的云端接口复核乐谱')
        self.symbols.setChecked(window.prefs.get('cloud_music',False))
        body.addWidget(self.symbols)
        body.addWidget(label('额外发送最多 6 处匿名音符片段，按接口计费。与画面辅助共用请求上限。',13,MUTED,wrap=True))
        self.dest=textline('选择乐谱保存位置')
        self.dest.setText(str(window.jobs.output))
        body.addWidget(label('乐谱保存位置',14,INK,True))
        body.addLayout(row((self.dest,1),button('更改',self.browse,'','folder')))
        body.addWidget(label('原有文件不会移动。可从「我的乐谱」打开旧任务。',12,MUTED))
        root.addWidget(panel)
        root.addLayout(row(None,button('取消',self.reject),button('保存设置',self.confirm,'primary')))
    def browse(self):
        loc=QFileDialog.getExistingDirectory(self,'选择输出文件夹',self.dest.text())
        if loc:self.dest.setText(loc)
    def confirm(self):
        dest=Path(self.dest.text())
        if not dest.is_absolute():
            warning(self,'请选择绝对路径。')
            return
        try:dest.mkdir(exist_ok=True,parents=True)
        except OSError as ex:return warning(self,ex)
        self.accept()


class Pairing(QDialog):
    def __init__(self,parent):
        super().__init__(parent)
        self.setWindowTitle('配对同一次演奏')
        self.resize(620,420)
        root=box(QVBoxLayout,self,22,13)
        root.addLayout(header('配对录像与演奏文件','按首页的选项检查画面，录像可以没有声音。'))
        cardw,body=card(18,9)
        self.music=textline('演奏 MIDI 或音频')
        self.video=textline('同次演奏的录像')
        for title,e,types in [('制谱来源',self.music,(MEDIA-VIDEO)|MIDI),('画面来源',self.video,VIDEO)]:
            body.addWidget(label(title,14,INK,True))
            body.addLayout(row((e,1),button('选择文件',lambda e=e,types=types:self.pick(e,types),'','folder')))
        self.shift=textline('留空自动同步')
        self.shift.setMaximumWidth(180)
        body.addLayout(row(label('画面偏移（秒）',14,INK,True),None,self.shift))
        body.addWidget(label('如画面 12 秒处的按键发生在录音第 2 秒，可填 10。',12,MUTED))
        root.addWidget(cardw)
        root.addLayout(row(None,button('取消',self.reject),button('配对并制谱',self.begin,'primary','play')))
    def pick(self,e,types):
        path=QFileDialog.getOpenFileName(self,'选择文件','','可用文件 ('+pattern(types)+')')[0]
        if path:e.setText(path)
    def begin(self):
        import math
        try:
            for e,ext in [(self.music,(MEDIA-VIDEO)|MIDI),(self.video,VIDEO)]:
                p=Path(e.text().strip())
                if not p.is_file() or p.suffix.lower() not in ext:
                    raise ValueError('请选择一个有效的演奏文件和同次拍摄的录像。')
            self.offset=float(self.shift.text()) if self.shift.text().strip() else None
            if self.offset is not None and not math.isfinite(self.offset):raise ValueError
        except ValueError as ex:
            return warning(self,str(ex) or '请填写有效的秒数。')
        self.accept()


class ScoreTile(QPushButton):
    """A focusable real score cover, with a separate keyboard-accessible menu."""
    def __init__(self, window):
        super().__init__()
        self.win=window
        self.setCursor(Qt.PointingHandCursor)
        self.setAutoDefault(False)
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
        self.more=tool('more','乐谱操作',self.menu)
        self.more.setParent(self)
        self.clicked.connect(self.open)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self.menu)
        self.pix=self.preview_key=None
        self.title=self.display_title=self.source=self.subtitle=''

    def bind(self,folder,meta):
        self.folder=folder
        self.title=meta.get('title') or folder.name
        self.source=origin_of(meta)
        if self.source=='B站':self.source='B 站视频'
        self.display_title=self.title
        if ' · ' in self.title:
            composer,self.display_title=self.title.split(' · ',1)
            self.source=composer
        edition,self.file=project_display(folder,meta)
        self.subtitle=self.source+'    ·    '+edition
        self.setAccessibleName('打开 '+self.title)
        self.more.setAccessibleName(self.title+' 的操作')
        self.setToolTip(self.title+'\n'+self.subtitle+'    '+date_of(meta))
        try:
            stamp=self.file.stat()
            key=self.file,stamp.st_mtime_ns,stamp.st_size,stamp.st_ino
        except OSError:
            key=None
        if key is None or key!=self.preview_key:
            self.preview_key=key
            self.pix=None
        self.update()

    def open(self):
        self.win.open_score(self.folder)

    def menu(self,*args):
        menu=QMenu(self)
        view=menu.addAction('查看乐谱')
        external=menu.addAction('打开 PDF')
        folder=menu.addAction('打开结果目录')
        menu.addSeparator()
        target=self.folder
        delete=menu.addAction(remove_caption(self.win,target))
        selected=menu.exec(self.more.mapToGlobal(self.more.rect().bottomLeft()))
        if selected==view:self.open()
        elif selected==external:open_file(self.file,self)
        elif selected==folder:open_file(target,self)
        elif selected==delete:self.win.remove_score(target)
        menu.deleteLater()

    def load_image(self):
        try:
            self.pix=thumbnail(self.file)
        except (OSError,ValueError,RuntimeError):
            self.pix=None
        self.update()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.more.move(self.width()-34,self.height()-55)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        w,h=self.width(),self.height()-63
        box=QRectF(2,2,w-4,h-4)
        p.fillRect(box,QColor('white'))
        if self.pix:
            scale=min(box.width()/self.pix.width(),box.height()/self.pix.height())
            image=QRectF(0,0,self.pix.width()*scale,self.pix.height()*scale)
            image.moveCenter(box.center())
            p.drawPixmap(image,self.pix,QRectF(self.pix.rect()))
        else:
            p.setPen(QColor('#566476'))
            p.drawText(box,Qt.AlignCenter,'PDF')
        active=self.hasFocus() or self.underMouse()
        p.setPen(QPen(QColor(colors['accent' if active else 'line']),2 if active else 1))
        p.drawRoundedRect(box,2,2)
        font=p.font()
        font.setPixelSize(15)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(colors['ink']))
        p.drawText(QRectF(2,h+8,w-37,25),Qt.AlignLeft|Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.display_title,Qt.ElideRight,w-40))
        font.setPixelSize(13)
        font.setBold(False)
        p.setFont(font)
        p.setPen(QColor(colors['sub']))
        p.drawText(QRectF(2,h+36,w-3,22),Qt.AlignLeft|Qt.AlignVCenter,
                   p.fontMetrics().elidedText(self.subtitle,Qt.ElideRight,w-5))
        p.end()


class Recent(QWidget):
    def __init__(self,window):
        super().__init__()
        self.win=window
        self.items=[]
        self.tasks=[]
        self.columns=5
        self.term=''
        self.sort_by='time'
        self.tiles=[ScoreTile(window) for _ in range(5)]
        root=box(QVBoxLayout,self,0,10)
        self.grid=QWidget()
        cards=box(QHBoxLayout,self.grid,gap=26)
        for tile in self.tiles:cards.addWidget(tile,1000)
        self.spacer=QWidget()
        cards.addWidget(self.spacer)
        self.cards=cards
        self.reflow=QTimer(self)
        self.reflow.setSingleShot(True)
        self.reflow.timeout.connect(self.layout_tiles)
        root.addWidget(self.grid)
        self.table=table(['乐谱','来源','版本','小节','创建时间'],[0,92,94,60,155])
        self.table.setCursor(Qt.PointingHandCursor)
        self.table.verticalHeader().setDefaultSectionSize(42)
        self.table.cellActivated.connect(self.open_row)
        library_actions(self.table,window,lambda:self.tasks[:5])
        self.table.setMinimumHeight(86)
        self.table.setMaximumHeight(355)
        root.addWidget(self.table)
        self.empty=label('',14,MUTED,wrap=True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(62)
        root.addWidget(self.empty)
        self.loader=QTimer(self)
        self.loader.setInterval(12)
        self.loader.timeout.connect(self.load_next)
        self.pending=[]

    def open_row(self,r,c=0):
        if 0<=r<len(self.tasks):self.win.open_score(self.tasks[r][0])

    def load_next(self):
        if not self.pending:
            self.loader.stop()
            return
        self.pending.pop(0).load_image()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.arrange()

    def arrange(self):
        # Showing extra covers can synchronously resize the parent scroll area.
        # Coalesce those changes and lay out every tile at the final width.
        self.reflow.start(0)

    def layout_tiles(self):
        width=self.width()
        cols=min(5,max(3,(width+22)//195))
        gap=28 if width>=1050 else 20
        tile_width=max(110,(width-gap*(cols-1))//cols)
        target=max(170,self.win.height()-(470 if self.win.height()<790 else 545))
        height=round(min(250,tile_width)*1.414)
        if height>target:height=max(round(tile_width*1.05),target)
        self.cards.setSpacing(gap)
        visible=min(cols,len(self.tasks))
        for i,tile in enumerate(self.tiles):
            tile.setVisible(i<visible)
            tile.setFixedHeight(height+63)
        self.spacer.setVisible(visible<cols)
        rest=(cols-visible)*tile_width+max(0,cols-visible-1)*gap
        self.cards.setStretch(5,round(1000*rest/tile_width))
        if self.columns!=cols:
            self.columns=cols
            self.start_loading()

    def start_loading(self):
        self.pending=[t for t in self.tiles[:min(self.columns,len(self.tasks))] if t.pix is None]
        if self.pending:self.loader.start()

    def populate(self,term='',sort_by='time',listing=False):
        self.loader.stop()
        self.pending=[]
        self.term,self.sort_by=term.strip().casefold(),sort_by
        seen=set()
        self.tasks=[]
        for f,m in self.items:
            text=' '.join((m.get('title',''),origin_of(m),Path(m.get('source','')).name))
            if self.term and self.term not in text.casefold():continue
            source=(m.get('origin') or {}).get('url') or m.get('source') or str(f)
            if not self.term and source in seen:continue
            self.tasks.append((f,m))
            seen.add(source)
        if sort_by=='title':self.tasks.sort(key=lambda item:item[1].get('title','').casefold())
        if sort_by=='oldest':self.tasks.reverse()
        self.grid.setVisible(not listing and bool(self.tasks))
        self.table.setVisible(listing and bool(self.tasks))
        self.empty.setVisible(not self.tasks)
        self.empty.setText('未找到匹配的乐谱。' if self.term else '选择文件或粘贴视频链接，开始制谱。')
        if listing:
            rows=self.tasks[:5]
            fill_scores(self.table,rows)
            self.table.setFixedHeight(40+len(rows)*42)
        else:
            for tile,(folder,meta) in zip(self.tiles,self.tasks):
                tile.bind(folder,meta)
            self.arrange()
            self.start_loading()


class Home(QWidget):
    def __init__(self,window):
        super().__init__()
        self.win=window
        self.root=root=box(QVBoxLayout,self,(43,36,43,26),0)
        self.listing=window.prefs.get('library_view')=='list'
        self.sort_by='time'
        self.search=textline('搜索乐谱')
        self.search.setAccessibleName('搜索乐谱')
        self.search.setFixedSize(224,38)
        self.search_icon=self.search.addAction(icon('search'),QLineEdit.LeadingPosition)
        self.search_icon.triggered.connect(self.search.setFocus)
        switch,actions=card((2,2,2,2),2,'card',True)
        self.grid_view=tool('grid','缩略图视图',lambda:self.change_view(False),check=True)
        self.list_view=tool('queue','列表视图',lambda:self.change_view(True),check=True)
        actions.addWidget(self.grid_view)
        actions.addWidget(self.list_view)
        root.addLayout(row(label('我的乐谱',28,INK,True),None,self.search,switch,gap=14))
        root.addSpacing(29)
        self.dropzone,body=card((24,23,24,14),0,'drop')
        self.choose=button('选择文件',window.browse,'primary','folder','选择一个或多个文件，立即开始制谱')
        self.choose.setFixedSize(156,46)
        self.invite=label('',14,MUTED,wrap=True)
        self.pair_button=button('配对录像',self.pair,'','link','已有音频或 MIDI 时，配上同次演奏的录像来识别指法')
        self.pair_button.setFixedSize(148,46)
        self.highlight(False)
        body.addLayout(row(self.choose,(self.invite,1),self.pair_button,gap=21))
        body.addSpacing(16)
        body.addWidget(divider())
        body.addSpacing(16)
        self.link=textline('粘贴 B 站或 YouTube 视频链接')
        self.link.setObjectName('link')
        self.link.setFixedHeight(44)
        self.link.setAccessibleName('视频链接')
        self.link.setAcceptDrops(False)
        self.link.returnPressed.connect(self.import_link)
        self.link_icon=self.link.addAction(icon('link'),QLineEdit.LeadingPosition)
        self.clip=self.link.addAction(icon('clip'),QLineEdit.TrailingPosition)
        self.clip.setToolTip('从剪贴板粘贴链接')
        self.clip.triggered.connect(self.paste)
        self.go=button('导入链接',self.import_link,'','enter','用这条视频链接制谱')
        self.go.setFixedSize(148,44)
        self.go.setEnabled(False)
        self.link.textChanged.connect(self.link_changed)
        body.addLayout(row((self.link,1),self.go,gap=16))
        body.addSpacing(9)
        self.sheet=QCheckBox('画面五线谱')
        self.sheet.setAccessibleName('自动识别画面五线谱')
        self.sheet.setToolTip('在本机读取视频里排版的五线谱，支持翻页和滚动。保留音频原稿，无声视频可直接出谱。')
        self.sheet.setChecked(bool(window.prefs.get('sheet',True)))
        self.sheet.toggled.connect(self.set_sheet)
        self.bars=QCheckBox('瀑布流')
        self.bars.setChecked(bool(window.prefs.get('waterfall',True)))
        self.bars.setToolTip('读取下落音条，独立核对音轨。无声视频可用完整键盘或手动校准制谱。')
        self.bars.toggled.connect(self.set_bars)
        self.fingering=QCheckBox('指法')
        self.fingering.setAccessibleName('识别印刷或演奏指法')
        self.fingering.setToolTip('读取 PDF 或视频中的印刷指法。视频有演奏手部时再跟踪手指。关闭后两项均跳过。')
        self.fingering.setChecked(bool(window.prefs.get('vision',True)))
        self.fingering.toggled.connect(self.set_fingering)
        self.hint=label('',13,MUTED,wrap=True)
        self.calibrate=button('校准音条',self.manual_bars,'plain',tip='手动指定本地视频的触键线和键盘范围')
        body.addLayout(row(self.sheet,self.bars,self.fingering,(self.hint,1),self.calibrate,gap=14))
        root.addWidget(self.dropzone)
        root.addSpacing(23)
        self.recent=Recent(window)
        self.subtitle=label('最近乐谱',19,INK,True)
        self.sort=button('按创建时间排序',self.sort_menu,'plain','down')
        self.sort.setLayoutDirection(Qt.RightToLeft)
        root.addLayout(row(self.subtitle,None,self.sort))
        root.addSpacing(17)
        root.addWidget(self.recent)
        self.show_all=button('全部乐谱',self.full_library,'plain','arrow')
        self.show_all.setLayoutDirection(Qt.RightToLeft)
        root.addSpacing(9)
        root.addLayout(row(None,self.show_all))
        root.addStretch()
        self.search.textChanged.connect(self.filter_items)
        self.search.returnPressed.connect(self.open_match)
        self.restyle()

    def restyle(self):
        for action,name in ((self.link_icon,'link'),(self.clip,'clip'),(self.search_icon,'search')):
            action.setIcon(icon(name,colors['sub']))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        w=self.width()
        side=22 if w<880 else min(46,w//24)
        self.root.setContentsMargins(side,20 if w<880 else 37,side,16)
        self.compact_layout(self.win.height()<790)
        self.search.setFixedWidth(187 if w<800 else 224)

    def compact_layout(self,compact):
        width=self.width()
        side=22 if width<880 else min(46,width//24)
        self.root.setContentsMargins(side,17 if compact else 37,side,12)
        for i,gap in ((1,14 if compact else 30),(3,11 if compact else 23),(5,9 if compact else 17)):
            self.root.itemAt(i).spacerItem().changeSize(0,gap)
        self.dropzone.layout().setContentsMargins(20 if compact else 24,13 if compact else 24,
                                                   20 if compact else 24,12 if compact else 14)
        for w in (self.choose,self.pair_button):w.setFixedHeight(38 if compact else 46)
        for w in (self.go,self.link):w.setFixedHeight(37 if compact else 44)
        for i in (1,3):self.dropzone.layout().itemAt(i).spacerItem().changeSize(0,11 if compact else 16)
        self.recent.arrange()

    def full_library(self):
        self.win.collection.search.setText(self.search.text())
        self.win.collection.mode.setCurrentIndex(0)
        self.win.library()

    def open_match(self):
        if len(self.recent.tasks)==1:self.recent.open_row(0)
        elif self.recent.tasks:self.full_library()

    def change_view(self,listing):
        self.listing=listing
        self.win.prefs['library_view']='list' if listing else 'grid'
        self.win.save()
        self.filter_items()

    def sort_menu(self):
        menu=QMenu(self)
        choices={}
        for key,text in [('time','按创建时间排序'),('oldest','最早创建优先'),('title','按曲名排序')]:
            choice=menu.addAction(text)
            choice.setCheckable(True)
            choice.setChecked(key==self.sort_by)
            choices[choice]=key
        action=menu.exec(self.sort.mapToGlobal(self.sort.rect().bottomLeft()))
        if action in choices:
            self.sort_by=choices[action]
            self.sort.setText(action.text()+'  ')
            self.filter_items()
        menu.deleteLater()

    def filter_items(self,*args):
        self.grid_view.setChecked(not self.listing)
        self.list_view.setChecked(self.listing)
        self.recent.populate(self.search.text(),self.sort_by,self.listing)
        self.subtitle.setText('搜索结果' if self.search.text().strip() else '最近乐谱')
        self.show_all.setText('查看全部结果  ' if self.search.text().strip() else '全部乐谱  ')
        self.sort.setVisible(bool(self.recent.tasks))
        self.list_view.parentWidget().setVisible(bool(self.recent.items))
        self.search.setVisible(bool(self.recent.items) or bool(self.search.text()))
        self.show_all.setVisible(bool(self.recent.items))

    def reload(self):
        self.recent.items=projects(self.win)
        self.filter_items()
        for field,key in ((self.fingering,'vision'),(self.bars,'waterfall'),(self.sheet,'sheet')):
            field.blockSignals(True)
            field.setChecked(bool(self.win.prefs.get(key,True)))
            field.blockSignals(False)
        self.update_mode()

    def set_fingering(self,enabled):
        self.win.prefs['vision']=bool(enabled)
        self.win.save()
        self.update_mode()

    def set_bars(self,enabled):
        self.win.prefs['waterfall']=bool(enabled)
        self.win.save()
        self.update_mode()

    def set_sheet(self,enabled):
        self.win.prefs['sheet']=bool(enabled)
        self.win.save()
        self.update_mode()

    def manual_bars(self):
        path=QFileDialog.getOpenFileName(self,'校准本地瀑布流视频','','视频 ('+pattern(VIDEO)+')')[0]
        if path:
            from .waterfall import calibrate
            calibrate(self.win,Path(path))

    def update_mode(self,refresh=False):
        # Only cache the display status, never credentials or a client.
        if refresh or not hasattr(self,'cloud_status'):
            self.cloud_status=readiness()
        state=self.cloud_status
        self.win.nav[3].setToolTip(state)
        self.calibrate.setVisible(self.bars.isChecked())
        if self.sheet.isChecked() or self.bars.isChecked() or self.fingering.isChecked():
            detail='链接会临时下载视频'
            if self.fingering.isChecked() and state in ('已启用云端','云端按需调用'):
                detail+=' · '+state
        else:
            detail='仅用音轨制谱，可稍后补识别指法'
        self.default_hint=detail
        self.link_changed(self.link.text())

    def highlight(self,active):
        self.invite.setText('松开即可开始制谱' if active else '或拖入音视频、PDF、MIDI、MusicXML')
        self.dropzone.setProperty('drag',active)
        self.dropzone.style().unpolish(self.dropzone)
        self.dropzone.style().polish(self.dropzone)
        self.dropzone.update()

    def link_changed(self,text):
        text=text.strip()
        valid=False
        message=getattr(self,'default_hint','')
        if text:
            try:
                link=parse(text)
                valid=True
                message=link.site+'  ·  '+getattr(self,'default_hint','')
            except ValueError as ex:
                message=str(ex)
        self.hint.setText(message)
        self.go.setEnabled(valid)
    def paste(self):
        value=QApplication.clipboard().text().strip()
        if URL.search(value):
            self.link.setText(value)
        else:
            self.link.clear()
            self.go.setEnabled(False)
            self.hint.setText('剪贴板中没有可用的 B 站或 YouTube 链接。')
        self.link.setFocus()
    def import_link(self):
        try:
            link=parse(self.link.text().strip())
            self.win.submit([link.url])
            self.link.clear()
        except ValueError as ex:
            warning(self,ex)
            self.link.setFocus()
    def options(self):
        dlg=ImportOptions(self.win)
        if dlg.exec():
            self.win.jobs.output=Path(dlg.dest.text())
            self.win.prefs.update(device=dlg.device.currentData(),vision=dlg.vision.isChecked(),output=dlg.dest.text(),
                                  waterfall=dlg.bars.isChecked(),sheet=dlg.sheet.isChecked(),
                                  compare=dlg.compare.isChecked(),cloud_music=dlg.symbols.isChecked(),
                                  feedback=dlg.feedback.isChecked(),reuse=dlg.reuse.isChecked())
            self.win.save()
            self.reload()
    def pair(self):
        if not any(c.isChecked() for c in (self.sheet,self.bars,self.fingering)):
            return warning(self,'请先勾选画面五线谱、瀑布流或指法。')
        dlg=Pairing(self.win)
        if dlg.exec():
            self.win.submit([dlg.music.text().strip()],video=dlg.video.text().strip(),offset=dlg.offset)


class Library(QWidget):
    def __init__(self,window):
        super().__init__()
        self.win=window
        self.items=[]
        self.all=[]
        root=box(QVBoxLayout,self,(27,23,27,24),16)
        root.addLayout(header('我的乐谱','双击打开，重新识别会保留旧版。',
                              button('返回主页',window.home,'plain','back'),
                              button('选择文件',window.browse,'primary','folder')))
        panel,body=card(18,13)
        self.search=textline('搜索曲名、来源或文件名')
        self.search.textChanged.connect(self.populate)
        self.mode=combo([('全部来源',''),('演奏视频','video'),('PDF 乐谱','pdf'),('有指法候选','finger'),('MIDI','midi'),('音频','audio')])
        self.mode.currentIndexChanged.connect(self.populate)
        body.addLayout(row((self.search,1),self.mode,button('刷新',self.reload,'','refresh')))
        self.table=table(['乐谱','来源','版本','小节','创建时间'],[0,92,94,60,155])
        self.table.itemActivated.connect(self.view)
        library_actions(self.table,window,lambda:self.items)
        body.addWidget(self.table,1)
        self.count=label('',13,MUTED)
        self.open=button('查看乐谱',self.view,'primary','scores')
        self.remove=button('删除乐谱',self.remove_selected,'danger','trash')
        self.remove.setEnabled(False)
        self.table.currentCellChanged.connect(self.update_selection)
        body.addLayout(row(self.count,None,self.remove,button('打开保存目录',self.folder,'','folder'),self.open))
        root.addWidget(panel)
    def reload(self):
        self.all=projects(self.win)
        self.populate()
    def populate(self,*args):
        self.items=[]
        term=self.search.text().strip().casefold()
        typ=self.mode.currentData()
        for f,m in self.all:
            if term and term not in (m.get('title','')+' '+origin_of(m)+' '+Path(m.get('source','')).name).casefold():continue
            if typ=='finger' and not m['_draft']:continue
            if typ=='video' and not (m.get('vision') or 'fingering' in m or m.get('origin')):continue
            if typ in ('midi','pdf') and m.get('mode')!=typ:continue
            if typ=='audio' and origin_of(m)!='音频':continue
            self.items.append((f,m))
        fill_scores(self.table,self.items)
        self.count.setText(f'共 {len(self.items)} 份乐谱' if self.items else '没有符合条件的乐谱')
        self.open.setEnabled(bool(self.items))
        if self.items:self.table.selectRow(0)
        self.update_selection()
    def update_selection(self,*args):
        i=self.table.currentRow()
        selected=0<=i<len(self.items)
        self.remove.setEnabled(selected)
        self.remove.setText('  '+(remove_caption(self.win,self.items[i][0]) if selected else '删除乐谱'))
    def remove_selected(self):
        i=self.table.currentRow()
        if 0<=i<len(self.items):self.win.remove_score(self.items[i][0])
    def view(self,*args):
        i=self.table.currentRow()
        if 0<=i<len(self.items):self.win.open_score(self.items[i][0])
    def folder(self):
        self.win.jobs.output.mkdir(exist_ok=True,parents=True)
        open_file(self.win.jobs.output,self)
