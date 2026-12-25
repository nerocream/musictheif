"""Desktop shell. The long-lived UI never loads the Torch models."""
from pathlib import Path
import os
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QKeySequence,QShortcut
from PySide6.QtWidgets import QMainWindow,QStackedWidget,QFileDialog
from .common import *
from .jobs import Jobs,QueuePanel
from .library import Home,Library,ALL_TYPES,file_filter,URL,parse,open_task
from .api import ApiPage
from .detail import Detail
from .chrome import Menus,DocumentBar
from .transport import Transport
from .theme import THEMES
from fingering.review import save_json


def desktop_preferences(path):
    """Use safe defaults for damaged individual fields in an older profile."""
    prefs=load_json(path,{})
    if not isinstance(prefs,dict):prefs={}
    output=prefs.get('output')
    if not isinstance(output,str) or not output.strip() or '\0' in output or not Path(output).is_absolute():
        prefs.pop('output',None)
    imports=prefs.get('imports')
    if isinstance(imports,list):
        prefs['imports']=[s for s in imports if isinstance(s,str) and s and '\0' not in s and Path(s).is_absolute()][:100]
    else:
        prefs.pop('imports',None)
    for field in ('vision','waterfall','sheet','compare','feedback','reuse','cloud_music'):
        if field in prefs and not isinstance(prefs[field],bool):
            prefs.pop(field)
    if prefs.get('device') not in ('auto','cpu','cuda'):
        prefs.pop('device',None)
    prefs.setdefault('sheet',prefs.get('vision',True) or prefs.get('waterfall',True))
    return prefs


class Window(QMainWindow):
    def __init__(self,paths=(),*,data=DATA):
        super().__init__()
        self.data=Path(data)
        self.pref_file=self.data/'preferences/desktop.json'
        self.prefs=desktop_preferences(self.pref_file)
        self.theme=self.prefs.get('theme','light')
        if not isinstance(self.theme,str) or self.theme not in THEMES:
            self.theme='light'
        if QApplication.instance().property('shipuTheme')!=self.theme:
            apply_theme(self.theme)
        self.jobs=Jobs(self.prefs.get('output') or self.data/'output')
        self.setWindowTitle(PRODUCT)
        self.statusBar().hide()
        self.statusBar().messageChanged.connect(lambda msg:self.statusBar().setVisible(bool(msg)))
        self.setAcceptDrops(True)
        self.setMinimumSize(920,590)
        bounds=QApplication.primaryScreen().availableGeometry()
        self.resize(min(1440,bounds.width()-64),min(900,bounds.height()-70))
        self.before=0
        center=QWidget()
        self.setCentralWidget(center)
        root=box(QVBoxLayout,center,0,0)
        self.stack=QStackedWidget()
        self.homepage=Home(self)
        self.queue=QueuePanel(self)
        self.collection=Library(self)
        self.api_page=ApiPage()
        self.transport=Transport(self)
        self.detail=Detail(self)
        self.review_page=None
        self.menus=Menus(self)
        self.bar=DocumentBar(self)
        root.addWidget(self.menus)
        root.addWidget(self.bar)
        self.old=button('打开旧任务',self.open_task,'plain','folder')
        self.gear=tool('gear','导入选项',self.homepage.options)
        self.rule=vertical_rule()
        self.draft_status=label('工作稿',13,MUTED)
        self.revision=button('生成修订版',self.make_revision,'primary','save')
        self.revision.setToolTip('另存工程、打印谱、MusicXML 和修订 MIDI    Ctrl+Shift+S')
        self.bar.add(self.old,self.rule,self.gear,self.detail.editor,self.detail.export,
                     self.draft_status,self.revision)
        main=box(QHBoxLayout,gap=0)
        root.addLayout(main,1)
        self.rail,left=card((12,26,12,16),4,'rail')
        self.rail.setFixedWidth(206)
        self.nav=[]
        for i,(title,symbol,slot) in enumerate([
            ('我的乐谱','scores',self.home),('任务队列','queue',lambda:self.show_page(1)),
            ('导入选项','options',self.homepage.options),('云端设置','cloud',self.api)]):
            if i==2:
                left.addSpacing(10)
                left.addWidget(divider())
                left.addSpacing(10)
            b=button(' '+title,slot,'nav',symbol)
            b.setCheckable(i!=2)
            b.setFixedHeight(44)
            b.setIconSize(QSize(20,20))
            b.setAccessibleName(title)
            left.addWidget(b)
            self.nav.append(b)
        left.addStretch()
        self.badge=button('',lambda:self.show_page(1),'plain')
        self.badge.hide()
        left.addWidget(self.badge)
        main.addWidget(self.rail)
        main.addWidget(self.stack,1)
        for page in (scroll(self.homepage),self.queue,self.collection,scroll(self.api_page),self.detail):
            self.stack.addWidget(page)
        self.api_page.saved.connect(self.preferences_saved)
        self.jobs.changed.connect(self.reflect)
        self.jobs.completed.connect(self.finished)
        self.shortcuts=[QShortcut(QKeySequence('Ctrl+O'),self,activated=self.browse),
                        QShortcut(QKeySequence('Ctrl+L'),self,activated=self.focus_link),
                        QShortcut(QKeySequence('Ctrl+R'),self,activated=self.reload)]
        self.show_page(0)
        if paths:
            QTimer.singleShot(200,lambda:self.submit(list(paths)))

    def open_task(self):
        open_task(self)

    def remove_score(self,folder):
        from .removal import remove
        return remove(self,folder)

    def show_score(self):
        if self.detail.folder:self.show_page(4,refresh=False)

    def make_revision(self):
        if self.review_page and self.stack.currentWidget() is self.review_page:
            self.review_page.export()

    def show_review(self):
        from .review import Review
        if not self.detail.folder or self.detail.review.isHidden():
            return
        try:
            folder=self.detail.work_folder
            if self.review_page and self.review_page.folder!=folder:
                if self.review_page.busy_export:
                    return warning(self,'请等待当前工作稿导出完成。')
                self.discard_view()
            if self.review_page is None:
                page=Review(self,folder)
                self.review_page=page
                self.stack.addWidget(page)
            self.show_page(5,refresh=False)
        except Exception as exc:
            self.sync_header()
            warning(self,exc,'无法打开编辑工作稿')

    def discard_view(self):
        page=self.review_page
        if page:
            self.review_page=None
            page.shutdown()
            self.stack.removeWidget(page)
            page.dispose_when_idle()

    def revision_ready(self,page,location):
        if self.review_page is not page or page.folder not in (
                self.detail.folder,self.detail.folder/'scorevideo'):return
        active=self.stack.currentWidget() is page
        try:
            self.detail.load(self.detail.folder,keep=True)
            ix=self.detail.versions.findData(str(location/'score'))
            if ix>=0:self.detail.versions.setCurrentIndex(ix)
            if active:self.show_score()
            self.statusBar().showMessage('修订版已生成，原稿已保留。可从“导出乐谱”另存文件。',6000)
        except Exception as ex:
            warning(self,ex,'已生成修订版，暂时无法预览')

    def set_theme(self,name):
        if name not in THEMES or name==self.theme:return
        self.theme=name
        self.setUpdatesEnabled(False)
        try:
            apply_theme(name)
            for bar in self.findChildren(Menus):
                bar.sync(name)
            self.homepage.restyle()
            self.prefs['theme']=name
            self.save()
        finally:
            self.setUpdatesEnabled(True)

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'rail'):
            self.homepage.compact_layout(self.height()<790)
            self.rail.setFixedWidth(168 if self.width()<1100 else min(214,self.width()//6))

    def sync_header(self):
        current=self.stack.currentIndex()
        reading=current==4
        editing=current==5
        document=reading or editing
        self.rail.setVisible(not document)
        for i,b in enumerate(self.nav):
            if b.isCheckable():b.setChecked(i==(0 if current in (0,2) else current))
        for w in (self.old,self.rule,self.gear):w.setVisible(not document)
        for w in (self.detail.editor,self.detail.export):w.setVisible(reading)
        for w in (self.draft_status,self.revision):w.setVisible(editing)
        self.menus.edit.menuAction().setVisible(editing)
        self.transport.attach(self.stack.currentWidget() if document else None)
        ready=bool(self.detail.folder)
        title=self.detail.meta.get('title','') if document and ready else ''
        self.bar.activate(2 if editing else 1 if reading else 0,title,score=ready,
                          review=ready and not self.detail.review.isHidden())
        self.setWindowTitle(title+' — '+PRODUCT if title else PRODUCT)

    def preferences_saved(self):
        self.homepage.update_mode(refresh=True)
        self.statusBar().showMessage('云端设置已保存，下一次识别时生效。',5000)

    def save(self):
        try:
            self.pref_file.parent.mkdir(exist_ok=True,parents=True)
            save_json(self.pref_file,self.prefs)
        except OSError as ex:
            warning(self,'无法保存偏好。'+str(ex))

    def show_page(self,index,refresh=True):
        if index==5 and self.review_page is None:
            index=4
        if index==4 and not self.detail.folder:
            index=2
        if index!=self.stack.currentIndex():
            self.statusBar().clearMessage()
        # Freeze the outgoing playhead before a library refresh or releasing
        # the editor's video can delay the page switch.
        if index not in (4,5) and self.transport.page is not None:
            self.transport.attach(None)
        if self.review_page and self.stack.currentWidget() is self.review_page and index!=5:
            self.review_page.suspend()
            self.detail.update_draft(self.review_page.model)
        self.stack.setCurrentIndex(index)
        if refresh:self.reload()
        self.sync_header()
        if index==5:self.review_page.resume()

    def reload(self):
        i=self.stack.currentIndex()
        if i==0:self.homepage.reload()
        elif i==2:self.collection.reload()
        elif i==4 and self.detail.folder:
            self.detail.load(self.detail.folder,keep=True)
        elif i==5 and self.review_page and not self.review_page.busy_export:
            self.review_page.reload()

    def home(self):self.show_page(0)
    def library(self):self.show_page(2)
    def api(self):self.show_page(3)
    def previous(self):self.show_page(self.before)
    def focus_link(self):
        self.home()
        self.homepage.link.setFocus()
        self.homepage.link.selectAll()
    def browse(self):
        files=QFileDialog.getOpenFileNames(self,'导入演奏或乐谱','',file_filter())[0]
        if files:self.submit(files)

    def submit(self,files,**opts):
        from soundfonts import FORMATS
        if files and all(Path(src).suffix.lower() in FORMATS and not URL.search(str(src)) for src in files):
            self.transport.open_sounds(files)
            return
        try:
            paths=[]
            for src in files:
                if URL.search(str(src)):
                    paths.append(parse(str(src)).url)
                elif opts.get('action')=='retry' or (Path(src).is_file() and Path(src).suffix.lower() in ALL_TYPES):
                    paths.append(str(Path(src).resolve()))
                elif Path(src).name=='run.json' and Path(src).is_file():
                    self.open_score(Path(src).parent,remember=True)
                else:
                    raise ValueError('无法导入 '+Path(src).name+'。请使用音视频、PDF、MIDI、MusicXML 或 B 站视频链接。')
            if not paths:return
            options={'device':self.prefs.get('device','auto')}
            if opts.get('action')=='retry':
                options['compare']=self.prefs.get('compare',True)
            else:
                options.update(vision=self.prefs.get('vision',True),waterfall=self.prefs.get('waterfall',True),
                               sheet=self.prefs['sheet'],
                               compare=self.prefs.get('compare',True),
                               cloud_music=self.prefs.get('cloud_music',False),
                               feedback=self.prefs.get('feedback',True),reuse=self.prefs.get('reuse',True))
            options.update(opts)
            first_index=len(self.jobs.tasks)
            for path in paths:
                self.jobs.add(path,**options)
            self.show_page(1)
            if self.jobs.active<0:self.queue.select_task(first_index)
        except (ValueError,OSError) as ex:
            warning(self,ex)

    def open_score(self,folder,remember=False,*,notices=None):
        try:
            folder=Path(folder).resolve()
            current=self.stack.currentIndex()
            changed=self.review_page and self.review_page.folder!=folder
            if changed and self.review_page.busy_export:
                warning(self,'正在生成修订版，完成后即可打开另一首乐谱。')
                return
            self.detail.load(folder,notices=notices)
            if changed:self.discard_view()
            if remember:
                old=self.prefs.get('imports',[])
                self.prefs['imports']=list(dict.fromkeys([str(folder)]+old))[:100]
                self.save()
            if current not in (4,5):self.before=current
            self.show_page(4,refresh=False)
        except Exception as ex:
            warning(self,ex,'无法载入乐谱')

    def reflect(self):
        count=sum(t.state in ('等待中','处理中') for t in self.jobs.tasks)
        self.badge.setText(f'还有 {count} 项任务' if count else '')
        self.badge.setVisible(bool(count))
        if self.stack.currentIndex() in (0,2):self.reload()

    def finished(self,index):
        task=self.jobs.tasks[index]
        if task.state=='已完成':
            if self.stack.currentIndex()==1 and not any(t.state=='等待中' for t in self.jobs.tasks):
                self.open_score(task.dest,notices=task.notes)
                self.statusBar().clearMessage()
            elif task.notes:
                if self.stack.currentIndex()==4 and self.detail.folder==task.dest:
                    self.detail.set_notices(task.notes,announce=True)
                else:
                    name=task.name if len(task.name)<=16 else task.name[:15]+'…'
                    self.statusBar().showMessage(f'{name} · 制谱完成 · {task.notes[0]}',10000)
            else:
                self.statusBar().showMessage('已生成乐谱 · '+task.name,6000)

    def keyPressEvent(self,event):
        if self.stack.currentIndex()==0 and event.matches(QKeySequence.Paste):
            self.homepage.paste()
            event.accept()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self,event):
        mime=event.mimeData()
        if mime.hasUrls() or (mime.hasText() and URL.search(mime.text())):
            if self.stack.currentIndex()==0:self.homepage.highlight(True)
            event.acceptProposedAction()
    def dragLeaveEvent(self,event):
        self.homepage.highlight(False)
        event.accept()
    def dropEvent(self,event):
        self.homepage.highlight(False)
        mime=event.mimeData()
        if mime.hasUrls():
            files=[url.toLocalFile() if url.isLocalFile() else url.toString() for url in mime.urls()]
        else:
            files=[mime.text()]
        event.acceptProposedAction()
        self.submit(files)

    def closeEvent(self,event):
        if self.review_page and self.review_page.busy_export:
            self.statusBar().showMessage('正在生成修订版，请稍后再退出。',5000)
            event.ignore()
            return
        if self.jobs.active>=0 or any(t.state=='等待中' for t in self.jobs.tasks):
            if not question(self,'还有任务正在运行','退出后将取消本次未完成的识别。已经生成的乐谱会保留。确定退出？'):
                event.ignore()
                return
            for i,task in enumerate(self.jobs.tasks):
                if task.state=='等待中':self.jobs.cancel(i)
            if self.jobs.active>=0:
                proc=self.jobs.proc
                self.jobs.cancel(self.jobs.active)
                proc.waitForFinished(4000)
        if self.transport.defer.isActive():
            self.transport.defer.stop()
            self.save()
        self.transport.timer.stop()
        self.transport.player.close()
        self.discard_view()
        self.detail.pages.release()
        super().closeEvent(event)
