"""The score editor and evidence inspector share the main window's document tab."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap, QImage, QShortcut, QKeySequence
from PySide6.QtWidgets import QSplitter, QCheckBox, QAbstractItemView
from .common import *
from .piano import KeyboardDock
from .livescore import LiveScore
from .coverage import stamp
from .project_info import project_details
from .note_list import NoteList, row_of, suggestion, name

from sources import can_fetch, temporary_video, verify_again
from fingering import review
from scoreedit import Score

FINGERS=('拇指','食指','中指','无名指','小指')
LENGTHS=[('全音符','whole'),('二分音符','half'),('四分音符','quarter'),
         ('八分音符','eighth'),('十六分音符','16th'),('三十二分音符','32nd'),('六十四分音符','64th')]


def index_of(row):
    return ((row or {}).get('score') or {}).get('xml_index')


class Review(QWidget):
    def __init__(self,window,folder):
        super().__init__()
        self.win=window
        self.folder=Path(folder)
        self.model=Score(self.folder)
        self.report=self.model.report
        self.meta=project_details(self.folder)
        self.origin=self.meta.get('origin',{})
        self.has_picture=bool(self.model.has_video or self.model.bar_rows)
        self.available=bool(self.has_picture and not self.meta.get('video_removed')
                            and Path(self.report.get('video','')).is_file())
        audio=Path(self.meta.get('source',''))
        self.silent=bool(self.meta.get('visual_only') or self.meta.get('sheet_only') or
                         (self.folder.name=='scorevideo' and (self.folder/'result.json').is_file()) or
                         (self.meta.get('mode')=='midi' and (self.meta.get('scene') or {}).get('has_audio') is False))
        self.original=audio if self.meta.get('mode')=='media' and audio.is_file() and not self.silent else None
        self.audio_only=bool(not self.has_picture and not self.silent and self.meta.get('mode')=='media'
                             and self.meta.get('video_removed') and can_fetch(self.meta))
        if self.audio_only:
            self.original=None
        self.borrow=self.downloading=self.audio_job=self.worker=self.clips=None
        self.leaving=self.paused=self.busy_export=self.pending=False
        self.moved=False
        self.pos=0.
        self.neighbors=None
        self.version=0
        self.pix=None
        self.rows=[]
        self.current=None
        self.place_pitch=None
        self.last_mode=0 if review.candidates(self.report) else 3
        self.confirm=window.revision
        self.mode=combo([('待确认指法','pending'),('全部候选','all'),('已核对','reviewed'),
                         ('全部音符','notes'),('画面疑点','cloud'),('音符差异','diff')])
        if any(r.get('reason')=='contact_conflict' for r in self.report['notes']):
            self.mode.addItem('指法冲突','contact_conflict')
        self.mode.setCurrentIndex(3)
        self.mode.setMinimumWidth(118)
        self.mode.setAccessibleName('筛选音符')
        if not self.model.has_video:
            for i in (0,1,4):self.mode.model().item(i).setEnabled(False)
            self.mode.model().item(5).setEnabled(bool(self.report['differences']))
        self.count=label('',13,MUTED)
        self.tally=ElidedLabel(13,False)
        self.tally.setAlignment(Qt.AlignVCenter|Qt.AlignRight)
        self.tally.setProperty('tone',MUTED)
        root=box(QVBoxLayout,self,0,0)
        toolbar,tools=card((12,5,12,6),5,'tools',True)
        toolbar.setFixedHeight(48)
        self.revert_btn=tool('undo','撤销  Ctrl+Z',self.revert)
        self.redo_btn=tool('redo','重做  Ctrl+Y',self.redo)
        self.prev=tool('back','上一音  ←',self.previous)
        self.next=tool('arrow','下一音  →',self.advance)
        self.bar_no=PositionSpin()
        self.bar_no.setRange(1,len(self.model.bars))
        self.bar_no.setSuffix(' 小节')
        self.bar_no.setFixedSize(101,32)
        self.bar_no.setAccessibleName('跳到小节')
        self.bar_no.setKeyboardTracking(False)
        self.bar_no.valueChanged.connect(lambda n:self.jump(n-1))
        self.transport=window.transport
        self.audio=tool('wave','回听原演奏约 3 秒',self.play,text='原声')
        self.audio.setVisible(not self.silent and (self.available or bool(self.original)))
        self.video_toggle=tool('video','并排查看原录像与谱面',self.toggle_video,check=True,text='录像')
        self.video_toggle.setChecked(self.available)
        self.video_toggle.setVisible(self.available)
        self.left_toggle=tool('panelLeft','音符列表',self.arrange,check=True)
        self.right_toggle=tool('panelRight','编辑工具',self.arrange,check=True)
        self.keyboard_toggle=self.transport.keyboard_toggle
        self.zoom_out=tool('minus','缩小谱面，增加每行小节数',lambda:self.zoom(-1))
        self.zoom_in=tool('add','放大谱面，减少每行小节数',lambda:self.zoom(1))
        for b in (self.left_toggle,self.right_toggle):b.setChecked(True)
        for item in (self.revert_btn,self.redo_btn,vertical_rule(),self.prev,self.bar_no,self.next,
                     self.audio,self.video_toggle):
            tools.addWidget(item)
        tools.addWidget(self.tally,1)
        for item in (self.zoom_out,self.zoom_in,vertical_rule(),self.left_toggle,self.right_toggle):
            tools.addWidget(item)
        root.addWidget(toolbar)
        self.split=split=QSplitter(Qt.Horizontal)
        split.splitterMoved.connect(self.panels_moved)
        split.setHandleWidth(1)
        split.setChildrenCollapsible(False)
        root.addWidget(split,1)
        self.left,panel=card(0,0,'side')
        self.left.setMinimumWidth(228)
        self.left.setMaximumWidth(420)
        top=box(QHBoxLayout,pad=(12,12,12,8),gap=8)
        top.addWidget(self.mode,1)
        top.addWidget(self.count)
        panel.addLayout(top)
        self.table=NoteList(self)
        self.table.picked.connect(self.goto)
        self.table.clicked.connect(self.list_clicked)
        panel.addWidget(self.table,1)
        split.addWidget(self.left)
        self.center,g=card(0,0,'side')
        self.center.setMinimumWidth(266)
        self.views=QSplitter(Qt.Vertical)
        self.views.setHandleWidth(3)
        self.views.setChildrenCollapsible(False)
        self.sheet=LiveScore(self.model)
        self.sheet.picked.connect(self.pick_note)
        self.sheet.pitch_dragged.connect(self.drag_pitch)
        self.sheet.turn.connect(self.turn)
        self.views.addWidget(self.sheet)
        self.player=QWidget()
        video=box(QVBoxLayout,self.player,pad=(0,0,0,3),gap=3)
        self.image=QLabel('选择要核对的音符')
        self.image.setObjectName('video')
        self.image.setAlignment(Qt.AlignCenter)
        self.image.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Ignored)
        self.image.setMinimumSize(145,74)
        video.addWidget(self.image,1)
        self.time=label('—',12,MUTED)
        self.step_back=tool('back','前一帧',lambda:self.step(-1))
        self.step_next=tool('arrow','后一帧',lambda:self.step(1))
        self.onset=tool('refresh','回到击键',lambda:self.step(0),text='回到击键')
        video.addLayout(row(None,self.step_back,self.time,self.step_next,self.onset,None,gap=3))
        self.views.addWidget(self.player)
        self.views.setSizes([320,230])
        self.views.splitterMoved.connect(lambda *_:QTimer.singleShot(1,self,self.update_pix))
        self.player.setVisible(self.available)
        g.addWidget(self.views,1)
        self.media,empty=card((12,6,12,6),7,'strip',True)
        self.prompt=label('原录像已清理。' if can_fetch(self.meta) else '找不到原录像。',13,MUTED,wrap=True)
        self.fetch=button('临时取回视频',self.fetch_video,'','video')
        self.fetch.setToolTip('临时下载原视频，离开此页后清理')
        self.fetch.setVisible(can_fetch(self.meta))
        if self.audio_only:
            self.prompt.setText('临时音轨已清理。')
            self.fetch.setText('  临时取回原声')
            self.fetch.setToolTip('优先下载独立音轨，离开此页后清理')
        self.local=button('选择原录像',self.local_video,'','folder')
        self.local.setToolTip('选择同一份原录像，仅在本机读取')
        empty.addWidget(self.prompt,1)
        empty.addWidget(self.fetch)
        empty.addWidget(self.local)
        self.media.setFixedHeight(53)
        self.media.setVisible((self.has_picture or self.audio_only) and not self.available)
        g.addWidget(self.media)
        split.addWidget(self.center)
        self.right,side=card(0,0,'side')
        self.right.setMinimumWidth(246)
        self.right.setMaximumWidth(392)
        tabs,tabrow=card((10,0,8,0),8,'tools',True)
        tabs.setFixedHeight(44)
        self.note_tab=button('音符',self.show_editor,'paneTab')
        self.finger_tab=button('指法',self.show_fingers,'paneTab')
        self.diff_tab=button('音符差异',lambda:self.mode.setCurrentIndex(5),'paneTab')
        for b in (self.note_tab,self.finger_tab,self.diff_tab):
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setFixedHeight(43)
            tabrow.addWidget(b)
        self.note_tab.setChecked(True)
        self.diff_tab.setVisible(bool(self.report.get('differences')))
        tabrow.addStretch()
        side.addWidget(tabs)
        self.panel,inner=card((16,16,16,13),13,'side')
        self.caption=label('',26,INK,True)
        self.measure=label('',13,INK,True)
        self.timestamp=label('',13,MUTED)
        inner.addLayout(row(self.caption,None,self.measure,None,self.timestamp,gap=4))
        inner.addWidget(divider())
        self.editor=self.build_editor()
        inner.addWidget(self.editor)
        self.kind=label('候选指法',13,MUTED)
        self.detail=label('',14,INK,True,wrap=True)
        self.detail.setAlignment(Qt.AlignRight|Qt.AlignVCenter)
        inner.addLayout(row(self.kind,(self.detail,1),gap=6))
        self.picker=QWidget()
        select=box(QVBoxLayout,self.picker,gap=12)
        self.adopt=button('采纳候选',self.accept_candidate,'primary','check')
        self.blank=button('留空',lambda:self.choose(''))
        self.blank.setMinimumWidth(68)
        self.adopt.setFixedHeight(40)
        self.blank.setFixedHeight(40)
        select.addLayout(row((self.adopt,1),self.blank))
        select.addSpacing(2)
        select.addWidget(divider())
        select.addWidget(label('指定指法',15,INK,True))
        self.fingers={}
        for key,text in [('L','左手'),('R','右手')]:
            controls=[label(text,13,MUTED)]
            for n in range(1,6):
                b=button(str(n),lambda v=key+str(n):self.choose(v),'finger')
                b.setToolTip(FINGERS[n-1])
                b.setAccessibleName(text+' '+str(n)+' 指 · '+FINGERS[n-1])
                b.setFixedHeight(35)
                b.setCheckable(True)
                b.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
                self.fingers[key+str(n)]=b
                controls.append((b,1))
            select.addLayout(row(*controls,gap=5))
        self.explanation=label('1 为拇指，5 为小指。',12,MUTED,wrap=True)
        select.addWidget(self.explanation)
        inner.addWidget(self.picker)
        self.changed=label('',13,MUTED,wrap=True)
        inner.addWidget(self.changed)
        self.apply_diff=button('在谱面上处理',self.apply_difference,'primary','pen')
        self.correct=button('标记 MIDI 修改',self.toggle,'muted')
        self.correct_export=button('另存修订 MIDI',self.export_changes,'','save')
        self.midi_tip=label('MIDI 标记单独保存，不会写入当前乐谱。',12,MUTED,wrap=True)
        for w in (self.apply_diff,self.correct,self.correct_export,self.midi_tip):inner.addWidget(w)
        inner.addStretch()
        self.scroll=scroll(self.panel)
        self.panel.setObjectName('side')
        side.addWidget(self.scroll,1)
        split.addWidget(self.right)
        split.setStretchFactor(0,0)
        split.setStretchFactor(1,1)
        split.setStretchFactor(2,0)
        split.setSizes([310,812,318])
        self.keyboard=self.piano=KeyboardDock(self.transport,editor=True)
        self.keymap=self.piano.keys
        self.key_action=self.piano.hint
        self.piano.preview.clicked.connect(self.listen_mode)
        self.keymap.pressed.connect(self.key_pressed)
        root.addWidget(self.keyboard)
        footer,status=card((15,0,15,0),15,'strip',True)
        footer.setFixedHeight(33)
        self.notice=ElidedLabel(12,False)
        self.keys_hint=label('',12,MUTED)
        self.follow_button=self.transport.follow_button()
        status.addWidget(self.follow_button)
        status.addWidget(self.notice,1)
        status.addWidget(self.keys_hint)
        root.addWidget(footer)
        self.timer=QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.render)
        self.mode.currentIndexChanged.connect(self.filter_changed)
        self.sheet.failed.connect(self.notice.setText)
        self.bind_keys()
        first=next((u for u,r in self.model.rows_by_id.items() if u in self.model.notes
                    and r.get('finger') and self.model.choice(u) is None),None)
        self.refill(first)

    def build_editor(self):
        editor=QWidget()
        form=box(QVBoxLayout,editor,gap=13)
        self.voice=QComboBox()
        self.voice.setAccessibleName('移动音符到谱表与声部')
        self.voice.setToolTip('把选中音移到另一行谱表或另一声部，保持音高、起点和时值')
        self.voice.setFixedHeight(31)
        self.voice.setMinimumWidth(108)
        self.voice.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
        self.voice.activated.connect(self.move_note)
        self.pitch_label=label('音高',14,INK,True)
        form.addLayout(row(self.pitch_label,(self.voice,1),gap=6))
        self.shifts=[]
        for value,title in [(-12,'−8 度'),(-1,'−半音'),(1,'+半音'),(12,'+8 度')]:
            b=button(title,lambda v=value:self.transpose(v),'pitch')
            b.setMinimumHeight(33)
            b.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Fixed)
            self.shifts.append(b)
        form.addLayout(row(*[(b,1) for b in self.shifts],gap=4))
        self.chord=button('添加和弦音',self.chord_mode,'editAction','add')
        self.chord.setCheckable(True)
        self.delete_btn=button('删音',self.delete,'editAction','trash')
        self.delete_btn.setToolTip('删除选中音符，保留后面音符的位置  Delete')
        self.chord.setToolTip('启用后点击下方琴键，在同一拍加入一个音')
        form.addLayout(row((self.chord,1),self.delete_btn,gap=6))
        form.addWidget(divider())
        self.duration_title=label('时值',14,INK,True)
        self.dotted=QCheckBox('附点')
        self.dotted.clicked.connect(self.change_duration)
        self.length=combo(LENGTHS)
        self.length.setAccessibleName('选择音符时值')
        self.length.activated.connect(self.change_duration)
        form.addLayout(row(self.duration_title,None,self.dotted))
        form.addWidget(self.length)
        self.duration_tip=label('',12,MUTED,wrap=True)
        form.addWidget(self.duration_tip)
        form.addWidget(divider())
        self.current_finger=label('未标注',13,MUTED)
        self.finger_link=tool('pen','编辑当前音指法',lambda:self.show_fingers(keep=True))
        form.addLayout(row(label('指法',14,INK,True),None,self.current_finger,self.finger_link,gap=5))
        return editor

    def bind_keys(self):
        actions={'Ctrl+Z':self.revert,'Ctrl+Y':self.redo,'Ctrl+Shift+Z':self.redo,
                 'Ctrl+Shift+S':self.export,'Escape':self.escape,'Delete':self.delete,
                 'Ctrl+S':self.saved_notice,
                 'Return':self.accept_candidate,'Enter':self.accept_candidate}
        for key,action in actions.items():
            shortcut=QShortcut(QKeySequence(key),self,activated=action)
            shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        for key,step in (Qt.Key_PageUp,-1),(Qt.Key_PageDown,1):
            QShortcut(QKeySequence(key),self,activated=lambda delta=step:self.turn(delta*self.sheet.measures))
        for key,action in [('Left',self.previous),('Right',self.advance),
                           ('Up',lambda:self.transpose(1)),('Down',lambda:self.transpose(-1)),
                           ('Ctrl+Up',lambda:self.transpose(12)),('Ctrl+Down',lambda:self.transpose(-12))]:
            shortcut=QShortcut(QKeySequence(key),self.sheet,activated=action)
            shortcut.setContext(Qt.WidgetShortcut)

    def saved_notice(self):
        self.notice.setText('工作稿已自动保存。用“生成修订版”另存工程、PDF 和 MIDI。')

    def escape(self):
        if self.sheet.drag:
            self.sheet.cancel_drag()
        elif self.chord.isChecked() or self.place_pitch is not None:
            self.place_pitch=None
            self.chord.setChecked(False)
            self.chord_mode()
        else:
            self.win.show_score()

    @property
    def edits(self):
        return self.model.state

    @property
    def diff(self):
        return self.mode.currentData()=='diff'

    @property
    def editing(self):
        return not self.diff and self.note_tab.isChecked()

    @property
    def note(self):
        return self.model.notes.get(index_of(self.current))

    @staticmethod
    def suggestion(row):
        return suggestion(row)

    def filter_changed(self,*_):
        mode=self.mode.currentData()
        self.place_pitch=None
        if mode=='diff':
            self.diff_tab.setChecked(True)
        elif mode=='notes':
            self.note_tab.setChecked(True)
        else:
            self.last_mode=self.mode.currentIndex()
            self.finger_tab.setChecked(True)
        self.refill(index_of(self.current))

    def set_filter(self,mode,tab,uid=None,*,difference=None):
        self.mode.blockSignals(True)
        self.mode.setCurrentIndex(mode)
        self.mode.blockSignals(False)
        tab.setChecked(True)
        self.refill(uid,difference=difference)

    def show_editor(self):
        self.set_filter(3,self.note_tab,index_of(self.current))

    def show_fingers(self,keep=False):
        uid=index_of(self.current)
        if uid in self.model.notes:
            try:uid=self.model.attack(uid)
            except ValueError as exc:
                self.notice.setText(str(exc))
        mode=3 if keep else self.last_mode
        if mode==0 and not any(r.get('finger') and u in self.model.notes and self.model.choice(u) is None
                               for u,r in self.model.rows_by_id.items()):
            mode=1 if review.candidates(self.report) else 3
        self.set_filter(mode,self.finger_tab,uid)

    def refill(self,uid=None,*,difference=None,preferred=0):
        mode=self.mode.currentData()
        self.rows=[]
        if self.diff:
            self.rows=self.report['differences']
        elif mode=='notes' or mode=='reviewed':
            for notes in self.model.by_bar:
                for n in sorted(notes,key=lambda x:(x.start,x.staff,x.voice,x.uid)):
                    if not n.visible:continue
                    if mode=='reviewed' and self.model.choice(n.uid) is None:continue
                    self.rows.append(row_of(self.model,n))
        else:
            for r in self.report['notes']:
                key=index_of(r)
                if key is not None and key not in self.model.notes:continue
                if mode in ('pending','all') and not r.get('finger'):continue
                if mode=='pending' and self.model.choice(key) is not None:continue
                if mode=='cloud' and not r.get('cloud_visibility'):continue
                if mode=='contact_conflict' and (key is None or r.get('reason')!=mode or
                        self.model.choice(key) is not None):continue
                self.rows.append(row_of(self.model,self.model.notes[key]) if key is not None else r)
        self.note_rows={index_of(row):i for i,row in enumerate(self.rows) if index_of(row) is not None}
        if difference is not None and self.diff:
            index=next((i for i,r in enumerate(self.rows) if r['id']==difference),0)
        else:
            index=next((i for i,r in enumerate(self.rows) if uid is not None and index_of(r)==uid),
                       max(0,min(preferred,len(self.rows)-1)))
        self.current=None
        self.table.refresh(self.rows,index)
        self.editor.setVisible(self.editing)
        self.sheet.drag_enabled=self.editing and not self.busy_export
        for w in (self.kind,self.detail):w.setVisible(not self.editing)
        self.picker.setVisible(not self.diff and not self.editing)
        for w in (self.apply_diff,self.correct,self.correct_export,self.midi_tip):w.setVisible(self.diff)
        self.correct.setEnabled(bool(self.rows) and not self.busy_export)
        self.keys_hint.setText('空格 播放/暂停    P 键盘    ↑ ↓ 半音    Ctrl+Z 撤销' if self.editing else
                               'Enter 采纳候选    Ctrl+Z 撤销    Ctrl+Y 重做' if not self.diff else
                               '谱面修改与演奏 MIDI 标记分开保存')
        self.scroll.verticalScrollBar().setValue(0)
        self.update_counts()
        if self.rows:self.goto(index)
        else:self.no_result()
        self.adjust_columns()
        QTimer.singleShot(0,self,self.adjust_columns)

    def no_result(self):
        self.version+=1
        self.pix=self.current=None
        self.timer.stop()
        self.keymap.highlight(None)
        self.chord_mode()
        self.caption.setText('—')
        self.measure.setText('无匹配项')
        self.timestamp.setText('')
        self.kind.setText('')
        self.detail.setText('指法冲突已处理完毕。' if self.mode.currentData()=='contact_conflict' else '可以切换筛选条件。')
        self.explanation.clear()
        self.image.setText('暂无画面')
        self.changed.hide()
        for b in self.fingers.values():b.setChecked(False)
        for b in (self.audio,self.next,self.prev,self.picker,self.editor,self.apply_diff):
            b.setEnabled(False)
        self.notice.setText('待确认指法已处理完毕，可切换到全部音符。' if self.mode.currentData()=='pending'
                            else '当前筛选没有可复核的音符。')

    def update_counts(self):
        doc=self.model
        labels=list(doc.state['labels'].values())+list(doc.state['manual'].values())
        total=sum(bool(value) for value in labels)
        bars=len(doc.state['measures'])
        changes=len(doc.state['changes'])
        self.count.setText(f'{len(self.rows)} 条')
        msg=f'已标注 {total} 处指法' if total else ''
        if bars:msg=f'已修改 {bars} 小节' + ('   ·   '+msg if msg else '')
        if self.diff:msg=f'已标记 {changes} 处 MIDI 修改'
        self.tally.setText(msg)
        self.revert_btn.setEnabled(bool(doc.undo) and not self.busy_export)
        self.redo_btn.setEnabled(bool(doc.redo) and not self.busy_export)
        self.revert_btn.setToolTip('撤销'+(doc.undo[-1].name if doc.undo else '')+'    Ctrl+Z')
        self.redo_btn.setToolTip('重做'+(doc.redo[-1].name if doc.redo else '')+'    Ctrl+Y')
        self.confirm.setEnabled(doc.modified and not self.busy_export)
        self.correct_export.setEnabled(changes>0 and not self.busy_export)
        self.win.draft_status.setText('正在生成…' if self.busy_export else
                                      '工作稿已保存' if doc.modified or changes else '工作稿 · 自动保存')

    def goto(self,i):
        if not 0<=i<len(self.rows):return
        r=self.current=self.rows[i]
        n=self.note
        uid=n.uid if n else None
        self.keymap.highlight(r['midi'],r.get('written',''))
        self.sheet.select(uid,browsing=self.transport.page is self and self.transport.browsing)
        # Changing a filter, advancing a fingering or undoing can move the
        # selection even without a mouse click. Follow silently while paused.
        if (n and self.transport.page is self and not self.transport.run
                and not self.transport.following and not self.transport.browsing):
            self.transport.point(uid,listen=False)
        self.prev.setEnabled(i>0)
        self.next.setEnabled(i+1<len(self.rows))
        self.caption.setText('休止符' if r['midi'] is None else r.get('written') or name(r['midi']))
        bar=(r.get('score') or {}).get('bar')
        self.measure.setText(f'第 {bar} 小节' if bar else '未定位')
        mapped=r.get('video_s') is not None
        recorded=mapped or uid in self.model.recorded
        self.timestamp.setText(stamp(r['onset_s']) if recorded else
                               '—' if self.model.has_video else '≈'+stamp(r['onset_s']))
        self.timestamp.setToolTip('演奏位置' if recorded else '未关联演奏' if self.model.has_video else '按谱面速度估算')
        if n:self.bar_no.sync_position(n.bar+1)
        self.audio.setEnabled(self.can_play_original() and not self.audio_job)
        self.changed.hide()
        self.picker.setEnabled(False)
        self.editor.setEnabled(self.editing and bool(n) and not self.busy_export)
        self.notice.setText('工作稿自动保存，生成修订版后可在“乐谱”页查看。')
        if self.editing and n:
            self.update_editor(n)
        elif self.diff:
            self.kind.setText('瀑布流' if 'bar_x' in r else '识别差异')
            self.detail.setText(review.KINDS[r['kind']])
            self.detail.setToolTip(r.get('explanation',''))
            self.explanation.setText(r.get('explanation',''))
            self.changed.setText('对照原演奏后，可直接修改工作稿。' if n else
                                 '此处未匹配到原谱音符。可选择谱面落点。' if r['kind']=='visual_only'
                                 else '当前工作稿没有对应音符。')
            self.apply_diff.setText({'audio_only':'从谱面删音','visual_only':'在谱面上补音',
                                     'early_release':'调整谱面时值'}[r['kind']])
            self.apply_diff.setEnabled(bool(n or r['kind']=='visual_only') and not self.busy_export)
            self.correct.setText('取消 MIDI 标记' if r['id'] in self.edits['changes'] else
                                 '标记 MIDI · '+review.OPERATIONS[r['kind']])
            self.changed.show()
        else:
            self.update_fingers(r,n)
        self.chord_mode()
        pos=(r.get('video_s'),r.get('original_midi',r.get('midi')))
        if self.pix and self.available and self.video_toggle.isChecked() and getattr(self,'last_frame',None)==pos:
            self.adjust_columns()
            return
        self.last_frame=pos
        self.version+=1
        self.pix=None
        self.timer.stop()
        if self.video_toggle.isChecked() and self.available:
            if r.get('video_s') is not None:self.step(0)
            else:
                self.image.setText('这个音符没有原录像定位')
                self.time.setText('—')
        for b in (self.step_back,self.step_next,self.onset):b.setEnabled(mapped)
        self.adjust_columns()

    def update_editor(self,n):
        dur=n.elem.findtext('type')
        self.length.setCurrentIndex(self.length.findData(dur))
        self.length.setPlaceholderText('整小节休止' if n.rest else '特殊时值')
        self.dotted.setChecked(n.elem.find('dot') is not None)
        group=self.model.groups[n.anchor]
        simple=all(q.simple and q.length==n.length for q in group)
        self.length.setEnabled(simple)
        self.dotted.setEnabled(simple and self.length.currentIndex()>=0)
        self.voice.clear()
        for title,target in self.model.voices(n):
            self.voice.addItem(title,target)
            if target==(n.staff,n.voice):self.voice.setCurrentIndex(self.voice.count()-1)
        self.voice.setEnabled(simple and not n.rest)
        self.pitch_label.setText('填入音符' if n.rest else '音高')
        self.delete_btn.setEnabled(not n.rest)
        self.chord.setEnabled(not n.rest and n.length>0)
        if n.rest:self.chord.setChecked(False)
        for b,step in zip(self.shifts,(-12,-1,1,12)):
            b.setEnabled(not n.rest and 21<=n.midi+step<=108)
        if not simple:
            tip='连音、延音或装饰音保留原时值。'
        elif len(group)>1:
            tip='时值作用于整个和弦，延长时只使用紧随的休止符。'
        elif n.rest:
            tip='选好时值，再点琴键就能在此处填音。'
        else:
            tip='缩短会补休止符，延长只使用后方的休止符。'
        self.duration_tip.setText(tip)
        value=self.model.label(n.uid)
        self.finger_link.setEnabled(not n.rest)
        hint=self.model.rows_by_id.get(n.uid,{})
        text=('左手 ' if value.startswith('L') else '右手 ')+value[-1]+' 指' if value else '未标注'
        if not value and hint.get('finger') and self.model.choice(n.uid) is None:
            text='原候选 · '+('左手 ' if hint['hand']=='L' else '右手 ')+str(hint['finger'])+' 指'
        self.current_finger.setText('—' if n.rest else text)

    def update_fingers(self,r,n):
        self.kind.setText('原候选指法' if r.get('original_midi',r['midi'])!=r['midi'] else '候选指法')
        desc=suggestion(r).replace('R','右手 ').replace('L','左手 ')
        if r.get('finger'):desc+=' 指  ·  '+FINGERS[int(r['finger'])-1]
        elif not r.get('hand'):desc='无候选'
        self.detail.setText(desc)
        why=review.REASONS.get(r.get('reason'),'')
        text='1 为拇指，5 为小指。' if why in ('候选','') else why+'。可手动标注。'
        trace=r.get('trajectory')
        contact=r.get('contact') or {}
        if r.get('reason')=='contact_conflict':
            def name(hand,digit):
                return ('左手' if hand=='L' else '右手')+str(digit)+' 指'
            original=name(contact['original_hand'],contact['original_finger'])
            tip=name(contact['hand'],contact['finger'])
            text=f'原候选为{original}，指尖轨迹指向{tip}。已留空，请核对。'
        elif contact.get('action') in ('added','confirmed') and r.get('finger'):
            text=f"两次识别和 {contact['votes']} 帧指尖位置一致，待确认。"
        elif r.get('temporal'):
            text='双窗口与手部轨迹一致，仍需确认。'
        elif trace and not r.get('finger'):
            side='左手' if trace['hand']=='L' else '右手'
            text=f"轨迹提示{side} {trace['finger']} 指，证据不足，未写入草稿。"
        if r.get('cloud_visibility'):
            text+='  画面提示 '+review.VISIBILITY.get(r['cloud_visibility'],'不确定')
            hint=r.get('cloud_hint') or {}
            if hint.get('finger'):
                text+=' · '+('左手' if hint['hand']=='L' else '右手')+str(hint['finger'])+' 指'
        up=r.get('release',{})
        if up:
            self.detail.setToolTip('松键 %.2f 秒    踏板延音至 %.2f 秒'%(up['key_up_s'],up['pedal_end_s']))
        else:self.detail.setToolTip('')
        if not n or n.rest:text='先在谱面上选择一个音符。'
        elif n.tied_in:text='请在延音线的起点标注指法。'
        self.explanation.setText(text)
        self.picker.setEnabled(bool(n and not n.rest and not n.tied_in) and not self.busy_export)
        self.adopt.setEnabled(bool(r.get('finger')))
        active=self.model.label(n.uid) if n else ''
        for value,b in self.fingers.items():b.setChecked(value==active)
        choice=self.model.choice(n.uid) if n else None
        if choice is not None:
            self.changed.setText('已标注为 '+choice.replace('R','右手 ').replace('L','左手 ')+' 指' if choice else '已留空')
            self.changed.show()

    def previous(self):
        i=self.table.currentRow()
        if i>0:
            self.table.selectRow(i-1)
            self.transport.point(index_of(self.current),listen=False)

    def advance(self):
        i=self.table.currentRow()
        if i+1<len(self.rows):
            self.table.selectRow(i+1)
            self.transport.point(index_of(self.current),listen=False)
        else:self.notice.setText('已到当前列表末尾。')

    def jump(self,bar):
        if not 0<=bar<len(self.model.bars):return
        if (self.transport.page is self and self.transport.browsing and self.transport.line
                and self.transport.line.cursor_bar(self.transport.position)==bar):
            self.transport.resume_follow()
            return
        notes=[n for n in self.model.by_bar[bar] if n.visible]
        if notes:
            n=min(notes,key=lambda n:(n.rest,n.start,n.staff))
            self.transport.browse(self)
            self.from_score(n.uid,place=False)
            if not self.transport.browsing:
                self.transport.point(n.uid,listen=False)
            elif self.sheet.track_playhead:
                # A filtered list may already have this row selected.
                self.sheet.select(n.uid,browsing=True)
        else:
            self.notice.setText('该小节没有可选音符。')

    def turn(self,step):
        current=self.model.notes.get(self.sheet.anchor)
        if current:
            target=max(0,min(len(self.model.bars)-1,current.bar+step))
            if target!=current.bar:self.jump(target)

    def zoom(self,delta):
        self.sheet.zoom=max(-3,min(3,self.sheet.zoom+delta))
        self.sheet.range=None
        self.sheet.engrave()
        self.update_zoom()

    def update_zoom(self):
        self.zoom_out.setEnabled(self.sheet.measures<min(6,len(self.model.bars)) and self.sheet.zoom>-3)
        self.zoom_in.setEnabled(self.sheet.measures>1 and self.sheet.zoom<3)

    def cursor_at(self,cue,bar=0,paused=False):
        if cue is None:
            self.sheet.follow(None)
            return
        uid=next((u for u in cue if u in self.model.notes and self.model.notes[u].bar==bar),None)
        if self.note and self.note.uid in cue and self.note.bar==bar:uid=self.note.uid
        if uid is None:
            uid=next((n.uid for n in self.model.by_bar[bar] if n.visible),None)
        if self.transport.browsing and self.note and self.note.bar==bar:
            self.transport.set_browsing(False)
        if self.transport.browsing:
            text=f'回到播放位置 · 第 {bar+1} 小节'
            if self.follow_button.text()!='  '+text:
                self.follow_button.setText('  '+text)
                self.follow_button.setAccessibleName(text+'，恢复自动跟谱')
            self.sheet.follow(uid,reveal=False)
            return
        # Move the inspector along with the cursor without changing the user's filter.
        # Programmatic table selection does not emit the mouse-only clicked() signal.
        if uid in self.note_rows and not self.diff and self.place_pitch is None and not self.sheet.drag:
            if self.table.currentRow()!=self.note_rows[uid]:
                self.table.selectRow(self.note_rows[uid])
        self.sheet.follow(uid)

    def list_clicked(self,idx):
        if not idx.isValid() or idx.row()>=len(self.rows):return
        row=self.rows[idx.row()]
        uid=index_of(row)
        if uid in self.model.notes:self.transport.point(uid)
        elif row['midi'] is not None and self.transport.options['preview']:
            self.transport.player.preview([row['midi']],self.transport.options['duration']/1000)

    def pick_note(self,uid):
        placing=self.place_pitch is not None
        self.from_score(uid)
        if not placing:self.transport.point(uid)

    def from_score(self,uid,place=True):
        if uid not in self.model.notes:return
        if self.place_pitch is not None and place:
            midi=self.place_pitch
            self.place_pitch=None
            self.edit(lambda:self.model.insert(uid,midi),listen=True)
            return
        if not self.diff and uid in self.note_rows:
            self.table.selectRow(self.note_rows[uid])
            return
        self.set_filter(3,self.note_tab,uid)

    def edit(self,operation,*,listen=False):
        if self.busy_export:return
        old=self.model.generation
        try:
            uid=operation()
        except (OSError,ValueError,KeyError) as exc:
            if self.note and self.editing:self.update_editor(self.note)
            self.notice.setText('未修改。'+str(exc))
            return
        if self.model.generation==old:return
        self.set_filter(3,self.note_tab,uid)
        self.transport.edited(self,uid,listen=listen)
        self.sheet.setFocus()
        self.notice.setText('已'+self.model.undo[-1].name+'，工作稿已自动保存。')

    def transpose(self,step):
        if not self.editing or not self.note or self.note.rest:return
        self.edit(lambda:self.model.set_pitch(self.note.uid,self.note.midi+step),listen=True)

    def drag_pitch(self,uid,midi):
        if self.editing and self.note and self.note.uid==uid:
            self.edit(lambda:self.model.set_pitch(uid,midi),listen=True)

    def move_note(self,*_):
        target=self.voice.currentData()
        if self.editing and self.note and target:
            self.edit(lambda:self.model.move(self.note.uid,*target))

    def change_duration(self,*_):
        if not self.editing or not self.note or not self.length.currentData():return
        self.edit(lambda:self.model.duration(self.note.uid,self.length.currentData(),self.dotted.isChecked()))

    def delete(self):
        if not self.editing or not self.note or self.note.rest:return
        self.edit(lambda:self.model.delete(self.note.uid))

    def listen_mode(self):
        if self.piano.preview.isChecked():self.chord.setChecked(False)
        self.chord_mode()

    def chord_mode(self):
        can_edit=self.editing and bool(self.note) and not self.busy_export and not self.transport.run
        self.piano.preview.setVisible(can_edit)
        if not can_edit:
            self.chord.setChecked(False)
            text='播放中，琴键仅用于试听' if self.transport.run else '点击或划过琴键试听'
        elif self.chord.isChecked():
            self.piano.preview.setChecked(False)
            if not self.keyboard_toggle.isChecked():self.keyboard_toggle.click()
            text='点击琴键，给当前和弦加音    Esc 结束'
        elif self.piano.preview.isChecked():
            text='点击或划过琴键试听，保留谱面'
        elif self.note.rest:
            text='点击琴键，在休止符处填入音符'
        else:
            text='点击琴键改音    Shift + 点击加和弦音'
        self.keymap.audition_only=not can_edit or self.piano.preview.isChecked()
        self.key_action.setText(text)
        self.keymap.setToolTip(text+'    Ctrl + 滚轮缩放    P 收起')

    def key_pressed(self,midi,shift=False):
        self.transport.player.preview([midi],12.)
        if self.keymap.audition_only or not self.note or self.busy_export or not self.editing:return
        if not 21<=midi<=108:
            self.notice.setText('此音在标准钢琴音域之外，仅试听。')
            return
        uid=self.note.uid
        if self.chord.isChecked() or (shift and not self.note.rest):self.edit(lambda:self.model.insert(uid,midi))
        else:self.edit(lambda:self.model.set_pitch(uid,midi))

    def choose(self,value,advance=False):
        if self.diff or self.busy_export or not self.note:return
        uid=self.note.uid
        row=self.table.currentRow()
        try:
            self.model.set_finger(uid,value)
        except (OSError,ValueError) as ex:
            self.update_fingers(self.current,self.note)
            self.notice.setText('未保存。'+str(ex))
            return
        if self.mode.currentData()=='contact_conflict':
            self.refill(preferred=row)
        elif self.mode.currentData()=='pending':
            if advance:
                self.refill(preferred=row)
            else:
                self.set_filter(1,self.finger_tab,uid)
        else:
            self.refill(uid)
            if advance and row+1<len(self.rows):self.advance()
        self.notice.setText('指法已保存并写入工作稿。' if value else '已清除这个音的指法。')

    def accept_candidate(self):
        if self.picker.isVisible() and self.picker.isEnabled() and self.current and self.current.get('finger'):
            self.choose(suggestion(self.current),advance=True)

    def travel(self,forward):
        if self.busy_export:return
        try:
            action=self.model.travel(forward)
        except (OSError,ValueError) as exc:
            self.notice.setText('未保存。'+str(exc))
            return
        if not action:return
        self.place_pitch=None
        uid=action.target if forward else action.source
        if action.diff_id is not None:
            self.set_filter(5,self.diff_tab,difference=action.diff_id)
        elif action.before['measures']!=action.after['measures']:
            self.set_filter(3,self.note_tab,uid)
            self.transport.edited(self,uid)
        else:
            mode=3
            row=self.model.rows_by_id.get(uid,{})
            if row.get('finger'):
                mode=0 if self.last_mode==0 and self.model.choice(uid) is None else 1
            elif row.get('reason')=='contact_conflict':
                mode=self.mode.findData('contact_conflict' if self.model.choice(uid) is None else 'reviewed')
            self.set_filter(mode,self.finger_tab,uid)
        self.notice.setText(('已重做' if forward else '已撤销')+action.name+'，工作稿已保存。')

    def redo(self):
        self.travel(True)

    def revert(self):
        self.travel(False)

    def toggle(self):
        if not self.diff or not self.current or self.busy_export:return
        try:
            self.model.toggle_difference(self.current)
            self.refill(difference=self.current['id'])
            self.notice.setText('已更新演奏 MIDI 标记，谱面保持不变。')
        except (OSError,ValueError) as exc:
            self.notice.setText('标记未保存。'+str(exc))

    def apply_difference(self):
        if not self.diff or not self.current or self.busy_export:return
        r=self.current
        if r['kind']=='visual_only':
            # With no aligned note, require an explicit target on the score.
            anchor=min((n for n in self.model.notes.values() if n.visible),
                       key=lambda n:abs(self.model.rows_by_id.get(n.uid,{}).get('onset_s',self.model.seconds(n))-r['onset_s']))
            self.set_filter(3,self.note_tab,anchor.uid)
            self.place_pitch=r['midi']
            self.notice.setText('请在谱面点选休止符或和弦落点，补入 '+name(self.place_pitch)+'。按 Esc 取消。')
        elif self.note and r['kind']=='audio_only':
            self.edit(lambda:self.model.delete(self.note.uid))
        elif self.note:
            self.show_editor()
            self.length.setFocus()
            self.notice.setText('请对照原声选择新的时值，剩余部分自动补休止符。')

    def export_changes(self):
        if self.busy_export:return
        try:
            dest=review.export_midi(self.folder)
            if question(self,'已另存修订 MIDI','保留当前工作稿，并用修订演奏重新制谱？'):
                self.win.submit([str(dest)])
            else:open_file(dest.parent,self)
        except Exception as ex:warning(self,ex)

    def export(self):
        if self.busy_export or not self.model.modified:return
        self.busy_export=True
        self.update_counts()
        self.notice.setText('正在生成独立的修订版，保留当前工作稿和原始演奏。')
        self.right.setEnabled(False)
        self.chord_mode()
        self.export_job=run_async(self.model.export,self.exported)

    def exported(self,result,err):
        self.busy_export=False
        self.right.setEnabled(True)
        self.update_counts()
        if self.current:self.goto(self.table.currentRow())
        if err:
            self.notice.setText('生成修订版失败，工作稿已保留。')
            warning(self.win,err,'未生成修订版')
        else:
            self.notice.setText('修订版已生成，工作稿可继续编辑。')
            self.win.revision_ready(self,result)

    def reload(self):
        uid=index_of(self.current)
        if self.model.saved!=self.model._fingerprint():
            self.win.show_score()
            self.win.discard_view()
            self.win.show_review()
            return
        self.sheet.release()
        self.refill(uid)

    def arrange(self):
        self.left.setVisible(self.left_toggle.isChecked())
        self.right.setVisible(self.right_toggle.isChecked())
        self.keyboard.setVisible(self.keyboard_toggle.isChecked())
        self.adjust_columns()

    def panels_moved(self,*_):
        self.moved=True
        self.adjust_columns()

    def adjust_columns(self):
        if not hasattr(self,'keyboard'):return
        compact=self.height()<670
        small=self.width()<1100
        self.piano.fit(self.height())
        self.panel.layout().setContentsMargins(12 if compact else 16,6 if compact else 16,
                                               12 if compact else 16,6 if compact else 13)
        self.panel.layout().setSpacing(4 if compact else 14)
        self.editor.layout().setSpacing(5 if compact else 13)
        self.picker.layout().setSpacing(5 if compact else 13)
        self.adopt.setFixedHeight(31 if compact else 38)
        self.blank.setFixedHeight(31 if compact else 38)
        for b in self.fingers.values():b.setFixedHeight(28 if compact else 35)
        self.explanation.setVisible(not compact or not self.current or not self.current.get('finger')
                                    or bool(self.current.get('contact')))
        self.prompt.setVisible(self.center.width()>=446)
        self.media.setToolTip(self.prompt.text())
        self.keys_hint.setVisible(self.width()>990)
        self.duration_tip.setVisible(not compact)
        for btn,title in [(self.video_toggle,'录像'),(self.audio,'原声')]:
            btn.setText('' if self.width()<1000 else '  '+title)
        col=self.table.viewport().width()
        show_answer=not self.diff and col>=282
        self.table.setColumnHidden(4,not show_answer)
        if show_answer:col-=46
        for i,size in enumerate((max(69,int(col*.33)),max(38,int(col*.18)),max(44,int(col*.20)))):
            self.table.setColumnWidth(i,size)
        self.table.setColumnWidth(4,46)
        self.table.verticalHeader().setDefaultSectionSize(34 if small else 38)
        self.update_zoom()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if not hasattr(self,'keyboard'):return
        if not self.moved:
            width=self.width()
            side=max(246,min(310,round(width*.24)))
            self.split.setSizes([side,max(270,width-2*side-10),side+8])
        self.adjust_columns()
        QTimer.singleShot(0,self,self.adjust_columns)
        if self.pix:QTimer.singleShot(1,self,self.update_pix)

    def toggle_video(self):
        show=self.available and self.video_toggle.isChecked()
        self.player.setVisible(show)
        if show:
            self.step(0)
        else:
            self.timer.stop()
            self.version+=1
            self.pending=False

    def resume(self):
        self.paused=False
        if self.available and self.video_toggle.isChecked():self.step(0)
        self.sheet.setFocus()
        self.update_counts()
        QTimer.singleShot(0,self,self.ensure_current)

    def ensure_current(self):
        if self.current and not self.leaving:
            idx=self.table.currentIndex()
            rect=self.table.visualRect(idx)
            if not self.table.viewport().rect().contains(rect):
                self.table.scrollTo(idx,QAbstractItemView.PositionAtCenter)

    def suspend(self):
        self.paused=True
        self.sheet.cancel_drag()
        self.timer.stop()
        self.version+=1
        self.pending=False
        self.pix=None
        self.image.clear()
        self.release_video()

    def shutdown(self):
        self.leaving=True
        self.suspend()
        self.sheet.release()

    def dispose_when_idle(self):
        if any((self.worker,self.downloading,self.audio_job,self.busy_export)):
            QTimer.singleShot(150,self,self.dispose_when_idle)
        else:
            self.deleteLater()

    def local_video(self):
        from PySide6.QtWidgets import QFileDialog
        from pipeline import VIDEO
        file=QFileDialog.getOpenFileName(self,'选择原录像','','视频 ('+' '.join('*'+e for e in sorted(VIDEO))+')')[0]
        if file:self.fetch_video(Path(file))

    def fetch_video(self,path=None):
        if self.downloading:return
        self.fetch.setEnabled(False)
        self.local.setEnabled(False)
        self.prompt.setText('正在核对录像…' if path else '正在临时取回原声…' if self.audio_only else '正在临时取回视频…')
        def get():
            if path:
                if self.origin.get('sha256'):
                    verify_again(path,self.origin)
                elif path.stat().st_size!=self.report['video_size'] or path.stat().st_mtime_ns!=self.report['video_mtime_ns']:
                    raise ValueError('文件与当时的录像不一致，请重新导入。')
                return None,path
            opts={'audio_only':True} if self.audio_only and self.origin.get('audio_only') else {}
            ctx=temporary_video(self.origin['url'],lambda _:None,verify=self.origin,**opts)
            video,_=ctx.__enter__()
            return ctx,video
        self.downloading=run_async(get,self.video_ready)

    def video_ready(self,result,err):
        self.downloading=None
        self.fetch.setEnabled(True)
        self.local.setEnabled(True)
        if err:
            if not self.leaving and not self.paused:
                self.prompt.setText('未能加载原声' if self.audio_only else '未能加载原录像')
                self.notice.setText(str(err)[:110])
            return
        self.borrow,path=result
        if self.leaving or self.paused:
            self.release_video()
            return
        try:
            stat=path.stat()
        except OSError:
            self.release_video()
            self.prompt.setText('所选录像已移走，请重新选择')
            return
        if self.audio_only:
            self.original=path
            self.media.hide()
            self.audio.show()
            self.audio.setEnabled(self.can_play_original())
            self.notice.setText('原声已就绪。选中音符后点「原声」试听附近的演奏。')
            return
        self.report.update(video=str(path),video_size=stat.st_size,video_mtime_ns=stat.st_mtime_ns)
        self.media.hide()
        self.available=True
        self.clips=None
        self.video_toggle.show()
        self.video_toggle.setChecked(True)
        self.player.show()
        self.audio.setVisible(not self.silent)
        self.audio.setEnabled(self.can_play_original())
        self.notice.setText('橙色箭头指向目标键。下方依次为击键前、击键时和击键后。')
        self.step(0)

    def release_video(self):
        if self.paused and not self.worker:
            self.clips=None
        if self.borrow and not self.worker and not self.audio_job:
            ctx,self.borrow=self.borrow,None
            ctx.__exit__(None,None,None)
            self.clips=None
            self.available=False
            if self.audio_only:self.original=None
            self.video_toggle.setChecked(False)
            self.video_toggle.hide()
            self.audio.setVisible(bool(self.original))
            self.player.hide()
            self.media.show()
            self.prompt.setText('临时音轨已清理。' if self.audio_only else '原录像已清理。')

    def step(self,amount):
        if not self.current or not self.available or self.leaving or self.paused or self.current.get('video_s') is None:return
        from vision.video import FPS
        if amount and 'bar_x' in self.current and self.neighbors:
            self.pos=self.neighbors[1+amount]
        else:
            period=self.current.get('period_s',1/FPS)
            self.pos=max(0.,self.pos+amount*period if amount else self.current['video_s'])
        self.neighbors=None
        self.time.setText(f'{self.pos:.2f} 秒')
        self.version+=1
        self.pix=None
        self.image.setText('读取画面中…')
        self.timer.start(75)

    def render(self):
        if self.leaving or self.paused:return
        if self.worker:
            self.pending=True
            return
        if not self.current or self.current.get('video_s') is None:return
        v,t,k=self.version,self.pos,self.current.get('original_midi',self.current['midi'])
        item=self.current
        def extract():
            if 'bar_x' in item:
                from waterfall.review import strip
                return v,*strip(self.report,item,t)
            from fingering.playback import Clips
            if self.clips is None:self.clips=Clips(self.report)
            return v,self.clips.strip(t,k)
        self.worker=run_async(extract,self.rendered)
    def rendered(self,data,error):
        self.worker=None
        if self.leaving or self.paused:
            self.release_video()
            return
        if error and self.current:self.image.setText(str(error)[:72])
        elif data and data[0]==self.version:
            self.audio.setEnabled(not self.audio_job)
            im=data[1]
            if len(data)>2:
                self.neighbors=data[2]
                self.pos=self.neighbors[1]
                self.time.setText(f'{self.pos:.3f} 秒')
            h,w=im.shape[:2]
            self.pix=QPixmap.fromImage(QImage(im.tobytes(),w,h,w*3,QImage.Format_RGB888).copy())
            self.update_pix()
        if self.pending:
            self.pending=False
            self.timer.start(1)
    def update_pix(self):
        if self.pix:self.image.setPixmap(self.pix.scaled(self.image.size(),Qt.KeepAspectRatio,Qt.SmoothTransformation))

    def can_play_original(self):
        return bool(not self.silent and self.current and (self.original or
                    (self.available and self.current.get('video_s') is not None)))

    def sound(self,job):
        if self.audio_job:return
        self.transport.pause()
        self.audio.setEnabled(False)
        def done(res,ex):
            self.audio_job=None
            if self.leaving or self.paused:self.release_video()
            if self.leaving:return
            self.audio.setEnabled(self.can_play_original())
            if ex:self.notice.setText('试听失败。'+str(ex)[:120])
        self.audio_job=run_async(job,done)

    def play(self):
        if not self.can_play_original():return
        from fingering.playback import play_audio,Clips
        r=self.current
        if self.available and r.get('video_s') is not None:
            t=self.pos if self.video_toggle.isChecked() else r['video_s']
            if 'bar_x' in r:
                # Paired MIDI has no waveform. Its camera recording, when it
                # has sound, must be sampled on the video clock.
                at=t if self.meta.get('mode')=='midi' else r['onset_s']+t-r['video_s']
                self.sound(lambda:play_audio(self.original or self.report['video'],at))
            else:
                self.sound(lambda:Clips(self.report).sound(t))
        elif self.original:
            self.sound(lambda:play_audio(self.original,r['onset_s']))

