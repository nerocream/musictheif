"""Sequential GPU jobs with structured messages and a non-blocking desktop."""
from dataclasses import dataclass,field
import json
import re
import sys
import time
from tempfile import TemporaryDirectory
from pathlib import Path

from PySide6.QtCore import QObject,Signal,QTimer,QProcess,QProcessEnvironment
from PySide6.QtWidgets import QTableWidget,QTableWidgetItem,QHeaderView,QAbstractItemView,QLabel,QProgressBar,QPlainTextEdit
from PySide6.QtGui import QColor,QPalette,QKeySequence,QShortcut
from PySide6.QtWidgets import QStyledItemDelegate,QStyleOptionViewItem
from .common import *
from .job_request import request_bytes
from completion import completion_notes
from fingering.review import save_json
from links import URL,parse
from pipeline import VIDEO,MIDI,MEDIA,XML


def local_engine():
    # The independent edition never runs Python from a neighbouring project
    # or a leftover library.path. The development launcher has no runtime.
    embedded=ROOT/'runtime/python.exe'
    if embedded.is_file() or (ROOT/'runtime/python311.dll').is_file():return embedded
    exe=ROOT/'.venv/Scripts/python.exe'
    return exe if exe.is_file() else Path(sys.executable).with_name('python.exe')


def describe(src):
    if URL.search(str(src)):
        return parse(src).name
    return Path(src).name


def display_time(seconds):
    n=max(0,round(seconds))
    return f'{n//60:02d}:{n%60:02d}'


def analysis_fraction(msg):
    # Progress text is advisory. Ignore broken, truncated or unbounded numbers.
    value=r'([0-9]{1,9}(?:\.[0-9]{1,9})?)'
    match=re.search('已分析 '+value+' / '+value+r'(?![\d.])',msg)
    if match and float(match[2])>0:
        return min(1.,float(match[1])/float(match[2]))
    return None


class CellStyle(QStyledItemDelegate):
    """Resolve the palette only for visible rows, even on a long review list."""
    def initStyleOption(self,option,index):
        super().initStyleOption(option,index)
        value=index.data(Qt.UserRole)
        if value in colors:
            option.palette.setColor(QPalette.Text,QColor(colors[value]))
        name=index.data(Qt.UserRole+1)
        if name:
            option.icon=icon(name,colors[PRIMARY])
            option.features|=QStyleOptionViewItem.HasDecoration


def table(headings,widths):
    t=QTableWidget(0,len(headings))
    t.setHorizontalHeaderLabels(headings)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(48)
    t.setShowGrid(False)
    t.setWordWrap(False)
    t.setItemDelegate(CellStyle(t))
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setFocusPolicy(Qt.NoFocus)
    t.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    t.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignVCenter|Qt.AlignLeft)
    t.horizontalHeader().setHighlightSections(False)
    for i,x in enumerate(widths):
        if x:
            t.horizontalHeader().setSectionResizeMode(i,QHeaderView.Fixed)
            t.setColumnWidth(i,x)
        else:
            t.horizontalHeader().setSectionResizeMode(i,QHeaderView.Stretch)
    return t


def set_cell(t,r,c,text,col=INK,ico=None,tip=None):
    item=QTableWidgetItem(str(text))
    item.setToolTip(tip or str(text))
    if col!=INK:item.setData(Qt.UserRole,col)
    if ico:item.setData(Qt.UserRole+1,ico)
    t.setItem(r,c,item)


@dataclass
class Task:
    args:dict
    name:str
    state:str='等待中'
    log:list=field(default_factory=list)
    dest:Path=None
    started:float=0
    ended:float=0
    phase:str='准备'
    pct:int=0
    error:str=''
    parallel:bool=False
    notes:tuple=()
    removing:bool=False
    def elapsed(self):
        return (self.ended or time.monotonic())-self.started if self.started else 0.
    def message(self,msg):
        if msg.startswith('输出目录 '):
            self.dest=Path(msg[5:])
            return
        self.log.append(msg)
        del self.log[:-220]
        if '复用已核对' in msg:
            self.phase='复用原稿'
            self.pct=60
        elif '视频' in msg and self.pct<8:
            self.phase='导入'
            self.pct=5
        if '同步处理谱面与画面' in msg:
            self.parallel=True
            self.phase='整理谱面与画面'
            self.pct=max(30,self.pct)
        if self.parallel:
            if '无指法原稿已保存' in msg:
                self.parallel=False
                self.phase='核对画面'
                self.pct=max(65,self.pct)
            else:
                fraction=analysis_fraction(msg)
                if fraction is not None:
                    self.pct=max(self.pct,40+int(fraction*41))
                elif '已处理第' in msg and self.pct<58:
                    self.pct+=2
                elif 'MuseScore' in msg:
                    self.pct=max(self.pct,58)
            return
        if str(self.args.get('src','')).lower().endswith('.pdf'):
            step=re.search(r'(第|谱行) ([0-9]{1,9}) / ([0-9]{1,9})(?!\d)',msg)
            if step and int(step[3]):
                start,span=(2,8) if step[1]=='第' else (10,77)
                self.phase='读取 PDF' if start==2 else f'识谱 {step[2]} / {step[3]}'
                self.pct=max(self.pct,start+min(span,round(span*int(step[2])/int(step[3]))))
            elif '正在对照 PDF' in msg or '正在核对演奏' in msg:
                self.phase='核对原谱'
                self.pct=max(self.pct,89)
            elif 'MuseScore' in msg:
                self.phase='排版并回读'
                self.pct=max(self.pct,94)
            return
        if '读取画面上的五线谱' in msg or 'homr · 谱行' in msg:
            self.phase='核对画面谱'
            self.pct=max(self.pct,52 if self.pct>=32 else 12)
        elif '本机抽样检查' in msg:
            self.phase='判断画面'
            self.pct=max(9,self.pct)
        elif '读取瀑布流' in msg:
            self.phase='读取瀑布流'
            self.pct=max(29,self.pct)
        elif '提取音轨' in msg or '分析 ' in msg and '秒钢琴' in msg:
            self.phase='提取音符'
            self.pct=max(self.pct,15)
        elif '错开分析窗口' in msg or 'Basic Pitch' in msg:
            self.phase='复核音符'
            self.pct=max(self.pct,28 if 'Basic Pitch' in msg else 22)
        elif '匹配逐拍速度' in msg or '个调性段' in msg:
            self.phase='速度与调性'
            self.pct=max(53,self.pct)
        elif '回放自校' in msg or '对照原音和制谱' in msg:
            self.phase='对照原音'
            self.pct=max(self.pct,98)
        elif '匿名乐谱片段' in msg:
            self.phase='云端复核'
            self.pct=max(97,self.pct)
        elif 'DuET' in msg or '已处理第' in msg:
            self.phase='整理谱面'
            self.pct=max(self.pct,min(max(32,self.pct+2),51))
        elif 'MuseScore' in msg:
            self.phase='导出候选谱' if self.pct>60 else '排版'
            self.pct=max(self.pct,96 if self.pct>60 else 55)
        elif '定位' in msg or '机位' in msg or '键位' in msg:
            self.phase='键盘定位'
            self.pct=max(63,self.pct)
        elif 'PianoLite' in msg:
            self.phase='识别指法'
            fraction=analysis_fraction(msg)
            self.pct=max(self.pct,68+int((fraction or 0)*23))
        elif '核对双窗口' in msg or '指尖复核' in msg:
            self.phase='指尖复核'
            self.pct=max(self.pct,94)
        elif '核对音画' in msg:
            self.phase='音画核对'
            self.pct=max(self.pct,93)


class Jobs(QObject):
    changed=Signal()
    starting=Signal(int)
    message=Signal(int,str)
    completed=Signal(int)
    def __init__(self,output):
        super().__init__()
        self.output=Path(output)
        self.tasks=[]
        self.active=-1
        self.proc=None
        self.data=b''
        self.aborted=False
        self.pending_done=None
        self.scratch=None

    def add(self,src,**opts):
        args=dict(src=str(src),base=str(self.output),**opts)
        name=describe(src)
        if opts.get('action')=='retry':
            data=load_json(Path(src)/'run.json',{})
            if isinstance(data,dict) and isinstance(data.get('title'),str) and data['title'].strip():
                name=data['title']
            name+=' · 重新识别'
        item=Task(args,name)
        self.tasks.append(item)
        self.changed.emit()
        if self.active<0:
            QTimer.singleShot(0,self.start_next)
        return len(self.tasks)-1

    def start_next(self):
        if self.active>=0:return
        i=next((j for j,t in enumerate(self.tasks) if t.state=='等待中'),-1)
        if i<0:return
        self.active=i
        self.data=b''
        self.aborted=False
        self.pending_done=None
        task=self.tasks[i]
        task.state='处理中'
        task.started=time.monotonic()
        task.message('正在启动独立识别进程…')
        proc=self.proc=QProcess(self)
        try:
            self.payload=request_bytes(task.args)
        except (TypeError,ValueError,OverflowError,RecursionError):
            task.error='任务参数无效，请检查文件路径、偏移和校准设置后重新导入。'
            self.finish(-1,drain=False)
            return
        proc.setWorkingDirectory(str(ROOT))
        env=QProcessEnvironment.systemEnvironment()
        for key in ('QT_PLUGIN_PATH','QT_QPA_PLATFORM','QT_QPA_PLATFORM_PLUGIN_PATH','QML2_IMPORT_PATH'):
            env.remove(key)
        env.insert('PIANOSCORE_DATA',str(DATA))
        # The parent survives a forced worker stop and owns all temporary media.
        try:
            self.scratch=TemporaryDirectory(prefix='shipu-job-')
        except OSError:
            task.error='无法建立临时目录，请检查临时磁盘的空间和写入权限。'
            self.finish(-1,drain=False)
            return
        env.insert('SHIPU_JOB_TEMP',self.scratch.name)
        proc.setProcessEnvironment(env)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(self.receive)
        proc.finished.connect(self.finish)
        proc.errorOccurred.connect(self.failed_start)
        proc.started.connect(self.deliver)
        self.changed.emit()
        self.starting.emit(i)
        exe=local_engine()
        proc.start(str(exe),['-I','-B','-u','-X','utf8',str(ROOT/'app/worker.py')])

    def _current(self):
        # A queued signal from a worker being disposed must never consume
        # output or finish a newer task.
        sender=self.sender()
        return (self.proc is not None and 0<=self.active<len(self.tasks)
                and (not isinstance(sender,QProcess) or sender is self.proc))

    def deliver(self):
        if not self._current():return
        try:
            if self.proc.write(self.payload)!=len(self.payload):
                self.tasks[self.active].error='无法将任务参数完整发送给识别进程。'
        finally:
            self.proc.closeWriteChannel()

    def receive(self):
        if not self._current():return
        self.data+=bytes(self.proc.readAllStandardOutput())
        lines=self.data.split(b'\n')
        self.data=lines.pop()[-64000:]
        item=self.tasks[self.active]
        for line in lines:
            if b'@shipu ' not in line:
                continue
            try:
                packet=json.loads(line.split(b'@shipu ',1)[1].decode('utf8'))
            except (ValueError,RecursionError):
                continue
            if (not isinstance(packet,list) or len(packet)!=2
                    or not all(isinstance(v,str) for v in packet)):continue
            kind,msg=packet
            if kind=='done':
                if msg and '\x00' not in msg:self.pending_done=Path(msg)
            elif kind=='failed':
                item.error=msg
            elif kind=='log':
                item.message(msg)
                self.message.emit(self.active,msg)

    def failed_start(self,error):
        if self._current() and error==QProcess.FailedToStart:
            self.tasks[self.active].error='引擎无法启动，请检查应用运行环境。'
            self.finish(-1,drain=False)

    def finish(self,code,*args,drain=True):
        if not self._current():return
        if drain:self.receive()
        self.payload=b''
        index=self.active
        task=self.tasks[index]
        task.ended=time.monotonic()
        if self.aborted:
            task.state='已取消'
            task.message('已取消识别。其他任务与已生成的乐谱仍然保留。')
            if task.dest:
                file=task.dest/'run.json'
                data=load_json(file)
                if isinstance(data,dict) and data.get('status')=='running':
                    try:
                        root=Path(task.args.get('base',self.output)).resolve()
                        if (file.resolve(strict=True).parent==task.dest.resolve()
                                and task.dest.resolve().parent.parent==root
                                and not file.is_symlink()):
                            data.update(status='cancelled',elapsed_s=round(task.elapsed(),2))
                            save_json(file,data)
                    except (OSError,RuntimeError,ValueError):pass
        elif code==0 and self.pending_done and (self.pending_done/'score.pdf').is_file():
            task.dest=self.pending_done
            task.state='已完成'
            task.pct=100
            m=load_json(task.dest/'run.json',{})
            if not isinstance(m,dict):m={}
            if isinstance(m.get('title'),str) and m['title'].strip():task.name=m['title']
            try:
                task.notes=completion_notes(m,task.args)
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
                task.notes=('制谱已完成，部分识别记录无法读取。',)
            task.phase=f'{len(task.notes)} 项制谱提示' if task.notes else '已完成'
            task.log.extend('制谱提示 · '+note for note in task.notes)
        else:
            task.state='未完成'
            task.error=task.error or f'识别进程提前结束（{code}）。可以重试或切换到 CPU。'
            task.message(task.error)
        self.proc.deleteLater()
        if self.scratch:
            try:
                self.scratch.cleanup()
            except OSError:
                task.message('系统正占用本次临时文件，请关闭播放器后清理临时目录。')
            self.scratch=None
        self.proc=None
        self.active=-1
        if task.removing:
            # Keep the active row until the worker exits and its scratch files
            # have been released. No result navigation for a removed task.
            self.tasks.pop(index)
        self.changed.emit()
        if not task.removing:self.completed.emit(index)
        QTimer.singleShot(0,self.start_next)

    def index_of(self,task):
        # A confirmation dialog may process other signals. Identical imports
        # are different jobs even when every dataclass field matches.
        return next((i for i,t in enumerate(self.tasks) if t is task),-1)

    def remove(self,task):
        i=self.index_of(task)
        if i<0 or task.removing:return
        if i==self.active:
            task.removing=True
            self.changed.emit()
            self.cancel(i)
            return
        self.tasks.pop(i)
        if self.active>i:self.active-=1
        self.changed.emit()

    def cancel(self,i):
        if i==self.active and self.proc:
            self.aborted=True
            self.proc.kill()
        elif 0<=i<len(self.tasks) and self.tasks[i].state=='等待中':
            self.tasks[i].state='已取消'
            self.changed.emit()


class QueuePanel(QWidget):
    def __init__(self,window):
        super().__init__()
        self.window=window
        self.jobs=window.jobs
        layout=box(QVBoxLayout,self,(27,23,27,24),16)
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.setInterval(1000)
        layout.addLayout(header('任务队列','',
                                button('添加素材',window.home,'primary','add')))
        self.table=table(['曲目或来源','状态','当前阶段','用时','操作'],[0,92,132,88,60])
        self.rows=()
        self.table.setFocusPolicy(Qt.StrongFocus)
        shortcut=QShortcut(QKeySequence(Qt.Key_Delete),self.table,activated=self.remove_current)
        shortcut.setContext(Qt.WidgetShortcut)
        # Selecting an earlier running job must not scroll new arrivals out of view.
        self.table.setAutoScroll(False)
        self.table.currentCellChanged.connect(self.select)
        self.table.cellDoubleClicked.connect(lambda row,col:self.show_result() if col!=4 else None)
        panel,inside=card(12,2)
        inside.addWidget(self.table)
        self.empty=label('还没有任务，选择「添加素材」开始。',14,MUTED)
        self.empty.setAlignment(Qt.AlignCenter)
        inside.addWidget(self.empty,1)
        layout.addWidget(panel,3)
        panel,inside=card(18,9)
        self.title=label('任务详情',16,INK,True)
        self.title.setMinimumWidth(1)
        self.title.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.go=button('查看乐谱',self.show_result,'primary','scores')
        self.stop=button('取消任务',self.cancel,'danger')
        self.retry=button('重新开始',self.again,'','refresh')
        self.associate=button('关联本地视频',self.local_copy)
        inside.addLayout(row((self.title,1),self.associate,self.stop,self.retry,self.go))
        self.progress=QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0,100)
        self.progress.setToolTip('按处理阶段估算。具体画面时长见下方记录。')
        inside.addWidget(self.progress)
        self.now=label('',13,MUTED,wrap=True)
        self.now.setMinimumHeight(28)
        self.details=button('查看记录',self.toggle_log,'plain','down')
        inside.addLayout(row((self.now,1),self.details))
        self.log=QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMinimumHeight(92)
        self.log.setMaximumBlockCount(200)
        inside.addWidget(self.log)
        self.log.setVisible(False)
        layout.addWidget(panel,2)
        self.detail=panel
        self.jobs.changed.connect(self.populate)
        self.jobs.starting.connect(self.select_task)
        self.jobs.message.connect(self.update_log)
        self.populate()

    def clock_state(self):
        running=self.isVisible() and self.jobs.active>=0
        if running and not self.timer.isActive():
            self.tick()
            self.timer.start()
        elif not running:
            self.timer.stop()

    def showEvent(self,event):
        super().showEvent(event)
        self.clock_state()

    def hideEvent(self,event):
        self.timer.stop()
        super().hideEvent(event)

    def toggle_log(self):
        show=self.log.isHidden()
        self.log.setVisible(show)
        self.details.setText('  收起记录' if show else '  查看记录')

    def current(self):
        row=self.table.currentRow()
        return self.rows[row] if 0<=row<len(self.rows) else None

    def select_task(self,index):
        if 0<=index<len(self.rows):
            self.table.selectRow(len(self.rows)-1-index)

    def populate(self):
        t=self.table
        # Display newest first. Keep the selected object and each row's
        # delete button attached to the same task across insertions/removals.
        old=self.current()
        row=t.currentRow()
        rows=tuple(reversed(self.jobs.tasks))
        added=len(rows)>len(self.rows)
        t.blockSignals(True)
        if len(rows)<len(self.rows):
            remaining={id(task) for task in rows}
            for i in reversed(range(len(self.rows))):
                if id(self.rows[i]) not in remaining:t.removeRow(i)
        while t.rowCount()<len(rows):t.insertRow(0)
        self.rows=rows
        self.empty.setVisible(not rows)
        t.setVisible(bool(rows))
        for i,task in enumerate(rows):
            set_cell(t,i,0,task.name,ico='music')
            set_cell(t,i,1,task.state,PRIMARY if task.state in ('已完成','处理中') else MUTED)
            set_cell(t,i,2,'正在停止…' if task.removing else task.phase,
                     'notice' if task.notes else MUTED,tip='\n'.join(task.notes))
            set_cell(t,i,3,display_time(task.elapsed()),MUTED)
            remove=t.cellWidget(i,4)
            if remove is None:
                remove=button('',lambda target=task:self.remove_task(target),'tool','trash')
                t.setCellWidget(i,4,remove)
            remove.setEnabled(not task.removing)
            remove.setAccessibleName('删除任务 '+task.name)
            remove.setToolTip('停止并删除任务' if task.state in ('处理中','等待中')
                              else '删除任务记录，保留乐谱和原文件')
        selected=self.jobs.index_of(old)
        if selected>=0:self.select_task(selected)
        elif rows:t.selectRow(min(max(0,row),len(rows)-1))
        if added:t.scrollToTop()
        t.blockSignals(False)
        self.select()
        self.clock_state()

    def select(self,*args):
        task=self.current()
        self.detail.setVisible(task is not None)
        if not task:
            self.title.clear()
            self.title.setToolTip('')
            self.now.clear()
            self.now.setToolTip('')
            self.log.clear()
            return
        self.title.setText(task.name)
        self.title.setToolTip(task.name)
        self.progress.setValue(task.pct)
        self.now.setText(task.notes[0] if task.notes else task.error or (task.log[-1] if task.log else '等待处理…'))
        self.now.setToolTip('\n'.join(task.notes))
        self.go.setVisible(task.state=='已完成' or bool(task.dest and (task.dest/'score.pdf').is_file()))
        self.stop.setVisible(not task.removing and task.state in ('处理中','等待中'))
        failed=task.state in ('已取消','未完成')
        self.retry.setVisible(failed)
        self.associate.setVisible(failed and bool(URL.search(task.args['src'])))
        self.log.setPlainText('\n'.join(task.log or ['正在等待前面的任务完成。']))
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def tick(self):
        i=self.jobs.active
        if 0<=i<len(self.rows):
            self.table.item(len(self.rows)-1-i,3).setText(display_time(self.jobs.tasks[i].elapsed()))

    def update_log(self,i,msg):
        if not 0<=i<len(self.rows):return
        task=self.jobs.tasks[i]
        if task.removing:return
        self.table.item(len(self.rows)-1-i,2).setText(task.phase)
        if self.current() is task:
            self.now.setText(msg)
            if not msg.startswith('输出目录 '):self.log.appendPlainText(msg)
            if '原稿已保存' in msg:self.go.setVisible(True)
            self.progress.setValue(task.pct)

    def show_result(self,*args):
        task=self.current()
        if task and task.dest and (task.dest/'score.pdf').is_file():
            self.window.open_score(task.dest,notices=task.notes)

    def remove_current(self):
        self.remove_task(self.current())

    def remove_task(self,task):
        if not task or task.removing or self.jobs.index_of(task)<0:return
        if task.state in ('处理中','等待中'):
            if not question(self,'删除任务',f'停止并删除「{task.name}」？\n原文件和已生成的乐谱会保留。'):
                return
        self.jobs.remove(task)

    def cancel(self):
        task=self.current()
        if task and question(self,'取消任务','停止当前识别并保留已完成的结果？'):
            self.jobs.cancel(self.jobs.index_of(task))

    def again(self,copy=None,*,item=None):
        if item is None:item=self.current()
        if item:
            args=item.args.copy()
            args.pop('base',None)
            if copy:args['local_copy']=str(copy)
            i=self.jobs.add(**args)
            self.select_task(i)

    def local_copy(self):
        from PySide6.QtWidgets import QFileDialog
        item=self.current()
        if item is None:return
        file=QFileDialog.getOpenFileName(self,'关联这条链接的本地视频','','视频 ('+' '.join('*'+ext for ext in sorted(VIDEO))+')')[0]
        if file:self.again(file,item=item)
