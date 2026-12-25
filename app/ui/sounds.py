"""Choose or audition one of the user's local SoundFont presets."""
from threading import Event
from collections import Counter
from PySide6.QtCore import QAbstractTableModel, QModelIndex
from PySide6.QtWidgets import (QAbstractItemView, QFileDialog, QHeaderView, QListWidget,
                               QListWidgetItem, QProgressBar, QTableView)
from .common import *
from soundfonts import BASIC, FORMATS
from pianoplayer import Piano


class PresetList(QAbstractTableModel):
    def __init__(self, transport):
        super().__init__()
        self.transport = transport
        self.source = BASIC
        self.rows = ()

    def filter(self, source, query):
        self.beginResetModel()
        self.source = source
        terms = query.casefold().split()
        self.rows = tuple(p for p in source.presets if all(
            term in f'{p.name.casefold()} {p.bank}:{p.program}' for term in terms))
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def headerData(self, section, orientation, role):
        if orientation==Qt.Horizontal and role==Qt.DisplayRole:
            return ('音色名称','库号','音色号')[section]
        if orientation==Qt.Horizontal and role==Qt.TextAlignmentRole:
            return Qt.AlignCenter if section else Qt.AlignLeft|Qt.AlignVCenter
        if orientation==Qt.Horizontal and role==Qt.ToolTipRole:
            return ('双击试听','Bank · 音色库编号','Program · 音色编号，从 0 开始')[section]

    def data(self, index, role):
        if not index.isValid():return
        p = self.rows[index.row()]
        col = index.column()
        if role==Qt.DisplayRole:
            return (p.name, str(p.bank), str(p.program))[col]
        if role==Qt.TextAlignmentRole and col:
            return Qt.AlignCenter
        if role==Qt.DecorationRole and col==0 and self.source.choose(p)==self.transport.voice:
            return icon('check',colors['accent'],16)
        if role==Qt.ToolTipRole:
            return f'{p.name}   ·   Bank {p.bank}   Program {p.program}\n双击试听'


def import_batch(library, paths, cancel):
    added, duplicates, errors = [], [], []
    for path in paths:
        if cancel.is_set():break
        try:
            source, fresh = library.add(path, cancel)
            (added if fresh else duplicates).append(source)
        except InterruptedError:
            break
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f'{Path(path).name}  {exc}')
    return added, duplicates, errors


class SoundDialog(QDialog):
    # One identical phrase at fixed velocities makes comparisons repeatable.
    PHRASE = ((230,(48,),75), (220,(55,),77), (220,(60,),80), (220,(64,),85),
              (320,(67,),91), (1150,(48,55,64,72),79))

    def __init__(self, transport):
        super().__init__(transport.win)
        self.setWindowTitle('钢琴音源')
        self.setAcceptDrops(True)
        self.resize(774,510)
        self.setMinimumSize(650,425)
        self.transport = transport
        self.library = transport.library
        self.source = transport.source
        self.candidate = None
        self.job = self.callback = None
        self.cancel = Event()
        self.closing = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.demo_step)
        self.held = ()
        self.demo_index = 0
        self.remember = {}
        self.sources = QListWidget()
        self.sources.setAccessibleName('音源库')
        self.sources.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sources.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.sources.setAcceptDrops(False)
        self.sources.currentRowChanged.connect(self.change_source)
        self.presets = PresetList(transport)
        self.table = QTableView()
        self.table.setAccessibleName('音色预设')
        self.table.setModel(self.presets)
        self.table.setAcceptDrops(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(31)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.Stretch)
        head.setSectionResizeMode(1, QHeaderView.Fixed)
        head.setSectionResizeMode(2, QHeaderView.Fixed)
        head.resizeSection(1,72)
        head.resizeSection(2,78)
        head.setHighlightSections(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.selectionModel().currentRowChanged.connect(self.change_preset)
        self.table.doubleClicked.connect(lambda idx:self.listen())
        self.search = textline('搜索音色名或编号')
        self.search.setAccessibleName('搜索音色名或编号')
        self.search.textChanged.connect(self.filter)
        self.search.returnPressed.connect(self.listen)
        self.search.setMaximumWidth(250)
        self.add = button('导入音源…',self.pick,'plain','add')
        self.add.setToolTip('选择一个或多个 SF2 / SF3 文件')
        self.remove = button('移除音源',self.remove_source,'plain','trash')
        self.test = button('试听',self.listen,'','play')
        self.test.setToolTip('用同一段旋律试听所选音色')
        self.apply = button('使用音色',self.use,'primary')
        self.cancel_button = button('取消',self.reject,'plain')
        self.cancel_button.setToolTip('不更换音色，保留已导入的音源')
        self.restore = button('恢复默认音色',self.default,'plain')
        self.restore.setToolTip('选中内置三角钢琴，点击「使用音色」后生效')
        self.count = label('',15,INK,True)
        self.current = ElidedLabel(13,False)
        self.notice = ElidedLabel(12,False)
        self.notice.setProperty('tone', MUTED)
        self.progress = QProgressBar()
        self.progress.setRange(0,0)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(3)
        self.progress.hide()
        root = box(QVBoxLayout,self,0,0)
        left, ll = card((15,12,15,10),9,'rail')
        left.setFixedWidth(240)
        ll.addLayout(row(label('音源库',15,INK,True),None,self.add,gap=5))
        ll.addWidget(self.sources,1)
        ll.addLayout(row(self.remove,None,gap=0))
        right, rl = card((16,12,16,10),9,'side')
        rl.addLayout(row(self.count,None,(self.search,1)))
        rl.addWidget(self.table,1)
        rl.addLayout(row(self.test,(self.current,1)))
        root.addLayout(row(left,(right,1),gap=0),1)
        root.addWidget(divider())
        footer = box(QVBoxLayout,pad=(16,9,16,12),gap=9)
        footer.addWidget(self.progress)
        footer.addWidget(self.notice)
        footer.addLayout(row(self.restore,None,self.cancel_button,self.apply))
        root.addLayout(footer)
        self.refresh(self.source.digest)
        self.message()

    def message(self, text='', *, error=False):
        self.notice.setProperty('tone', 'danger' if error else MUTED)
        self.notice.style().unpolish(self.notice)
        self.notice.style().polish(self.notice)
        self.notice.setText(text or '可拖入 SF2 或 SF3 文件。应用会在本机保存一份副本，原文件保持不变。')

    def refresh(self, digest):
        self.banks = self.library.all()
        self.sources.blockSignals(True)
        self.sources.clear()
        selected = 0
        names=Counter(s.name for s in self.banks)
        for i, source in enumerate(self.banks):
            if source.digest==digest:selected=i
            item = QListWidgetItem(self.sources)
            item.setSizeHint(QSize(100,56))
            item.setData(Qt.AccessibleTextRole,source.name)
            box_widget = QWidget()
            box_widget.setAttribute(Qt.WA_TransparentForMouseEvents)
            content = box(QVBoxLayout,box_widget,(10,6,8,6),2)
            title = ElidedLabel(14, True)
            text = Path(source.name).stem if source.path else source.name
            if names[source.name]>1:
                text += ' · '+source.digest[:6]
            title.setText(text)
            active = label('使用中',11,PRIMARY,True)
            active.setVisible(source.digest==self.transport.source.digest)
            content.addLayout(row((title,1),active,gap=3))
            info = '内置' if not source.path else f'{source.path.suffix[1:].upper()} · {source.size/1048576:.1f} MB'
            info += f' · {len(source.presets)} 种音色'
            if source.path and not source.path.is_file():
                info = '副本缺失，请重新导入'
            line = ElidedLabel(12,False)
            line.setProperty('tone',MUTED)
            line.setText(info)
            content.addWidget(line)
            item.setToolTip(source.name+'\n'+info)
            self.sources.setItemWidget(item,box_widget)
        self.sources.setCurrentRow(selected)
        self.sources.blockSignals(False)
        self.change_source(selected)

    def change_source(self, i):
        if i<0:return
        self.source = self.banks[i]
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.filter()
        self.message()

    def filter(self):
        self.stop_demo()
        self.presets.filter(self.source,self.search.text())
        preferred = self.remember.get(self.source.digest) or self.transport.last_preset(self.source)
        rows = self.presets.rows
        if rows:
            i = rows.index(preferred) if preferred in rows else 0
            self.table.selectRow(i)
            self.table.scrollTo(self.presets.index(i,0))
        self.change_preset()

    def selected(self):
        index = self.table.currentIndex()
        if index.isValid() and index.row()<len(self.presets.rows):
            return self.presets.rows[index.row()]

    def change_preset(self, *args):
        self.stop_demo()
        preset = self.selected()
        if preset:
            self.remember[self.source.digest] = preset
        if self.candidate and (not preset or self.candidate.voice!=self.source.choose(preset)):
            self.discard()
        self.sync()

    def sync(self):
        available = self.job is None
        preset = self.selected()
        valid = bool(preset and (not self.source.path or self.source.path.is_file()))
        for w in (self.table,self.search,self.sources,self.add,self.restore):
            w.setEnabled(available)
        for w in (self.test,self.apply):w.setEnabled(available and valid)
        self.remove.setEnabled(available and bool(self.source.path))
        self.progress.setVisible(not available)
        self.count.setText(f'{len(self.presets.rows)} 种音色')
        if not preset:self.current.setText('没有匹配的音色')
        elif not valid:self.current.setText('副本缺失，请重新导入')
        elif self.source.choose(preset)==self.transport.voice:
            self.current.setText('当前使用 · '+preset.name)
        else:self.current.setText('已选 · '+preset.name)

    def busy(self, text, fn, callback):
        self.cancel.clear()
        self.callback=callback
        self.message(text)
        self.job=run_async(fn,self.finished_job)
        self.sync()

    def finished_job(self, result, error):
        callback,self.callback,self.job=self.callback,None,None
        if self.closing:
            if isinstance(result,Piano):result.close()
            self.reject()
            return
        self.sync()
        self.message()
        if error:
            self.message(str(error),error=True)
            return
        callback(result)

    def pick(self):
        paths,_ = QFileDialog.getOpenFileNames(self,'导入钢琴音源','',
                                                'SoundFont 音源 (*.sf2 *.sf3)')
        if paths:self.import_files(paths)

    def dragEnterEvent(self,event):
        urls = event.mimeData().urls()
        if not self.job and urls and all(u.isLocalFile() and
                Path(u.toLocalFile()).suffix.lower() in FORMATS for u in urls):
            event.acceptProposedAction()

    def dropEvent(self,event):
        if self.job:return
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.import_files(paths)

    def import_files(self, paths):
        if self.job or not paths:return
        self.discard()
        self.busy(f'正在复制并检查 {len(paths)} 个音源…',
                  lambda:import_batch(self.library,paths,self.cancel),self.imported)

    def imported(self, result):
        added, duplicates, errors = result
        if added or duplicates:
            self.refresh((added or duplicates)[0].digest)
        parts = []
        if added:parts.append(f'已导入 {len(added)} 个音源')
        if duplicates:parts.append(f'{len(duplicates)} 个已在音源库中')
        if errors:
            parts.append(f'{len(errors)} 个未导入')
            self.message('，'.join(parts)+'。'+errors[0],error=True)
            if len(errors)>1:warning(self,'\n'.join(errors),'未能导入的音源')
        else:self.message('，'.join(parts)+'。选择音色后可先试听。')

    def default(self):
        self.remember[BASIC.digest] = BASIC.presets[0]
        if self.sources.currentRow()==0:self.change_source(0)
        else:self.sources.setCurrentRow(0)
        self.message('已选中内置三角钢琴，点击「使用音色」确认。')

    def remove_source(self):
        source=self.source
        if not source.path or self.job:return
        active = source.digest==self.transport.source.digest
        self.stop_demo()
        note = '同时切回内置三角钢琴。' if active else ''
        if not question(self,'移除音源',f'从音源库移除「{source.name}」？\n'
                        '只会删除应用保存的副本，原始文件将保留。'+note):return
        self.discard()
        def remove(prepared):
            try:self.library.remove(source)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                if prepared:prepared.close()
                self.message('无法移除音源。'+str(exc),error=True)
                return
            self.transport.forget_sound(source)
            if prepared:self.transport.use_sound(BASIC,BASIC.presets[0],prepared)
            self.remember.pop(source.digest,None)
            self.refresh(self.transport.source.digest)
            self.message('已移除音源副本。'+note)
        if active:self.busy('正在切回内置三角钢琴…',Piano,remove)
        else:remove(None)

    def prepare(self, *, listen):
        preset = self.selected()
        if self.job or not preset:return
        source = self.source
        voice = source.choose(preset)
        self.stop_demo()
        def ready(piano):
            if listen:
                self.candidate = piano
                self.demo_index = 0
                self.test.setText('  停止')
                set_symbol(self.test,'stop')
                self.demo_step()
            else:
                self.candidate = None
                self.transport.use_sound(source,preset,piano)
                self.accept()
        if self.candidate and self.candidate.voice==voice:
            ready(self.candidate)
            return
        self.discard()
        def load():
            piano=Piano(voice)
            try:
                # Transfer a ready-to-play synth. Driver setup also belongs on
                # this worker, before closing the dialog and resuming the score.
                piano.connect()
            except OSError:
                if listen:
                    piano.close()
                    raise
            except Exception:
                piano.close()
                raise
            return piano
        self.busy('正在加载「'+preset.name+'」…',load,ready)

    def listen(self):
        if not self.test.isEnabled():return
        if self.timer.isActive():self.stop_demo()
        else:self.prepare(listen=True)

    def demo_step(self):
        for pitch in self.held:self.candidate.lift(1,pitch)
        if self.demo_index==len(self.PHRASE):
            self.stop_demo()
            return
        duration,self.held,velocity=self.PHRASE[self.demo_index]
        for pitch in self.held:self.candidate.press(1,pitch,velocity)
        self.demo_index+=1
        self.timer.start(duration)

    def stop_demo(self):
        self.timer.stop()
        if self.candidate:self.candidate.silence(1)
        self.held=()
        self.test.setText('  试听')
        set_symbol(self.test,'play')

    def discard(self):
        self.stop_demo()
        if self.candidate:
            self.candidate.close()
            self.candidate=None

    def use(self):
        if not self.apply.isEnabled():return
        if self.source.choose(self.selected())==self.transport.voice:
            self.accept()
        else:
            self.prepare(listen=False)

    def done(self, result):
        if self.job:
            self.closing=True
            self.cancel.set()
            self.cancel_button.setEnabled(False)
            self.message('正在取消…')
            return
        self.discard()
        super().done(result)
