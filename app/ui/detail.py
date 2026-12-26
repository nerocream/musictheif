"""Page-by-page PDF viewer and traceable score versions."""
import shutil
import re
from tempfile import NamedTemporaryFile
from xml.etree.ElementTree import ParseError
from .pages import Pages
from .project_info import draft_summary,editable_layout,project_details,record
from .piano import KeyboardDock
from PySide6.QtGui import QKeySequence,QPixmap,QShortcut
from sources import can_fetch,project_video
from PySide6.QtWidgets import QFileDialog,QSplitter,QStackedWidget,QMenu
from .common import *
from .library import date_of,origin_of
from .jobs import display_time
from .pdfpair import available as _has_performance
from completion import completion_notes

def copy_export(source,destination):
    # A failed copy (including a full disk) must not truncate an existing export.
    from engine import publish_file
    before=source.stat()
    with NamedTemporaryFile(dir=destination.parent,prefix='.export-',delete=False) as f:
        temp=Path(f.name)
    try:
        shutil.copy2(source,temp)
        after=source.stat()
        if (not before.st_size or temp.stat().st_size!=before.st_size
                or after.st_mtime_ns!=before.st_mtime_ns or after.st_size!=before.st_size):
            raise OSError('导出时源文件为空或已变更，请确认文件后重试。')
        publish_file(temp,destination)
    finally:
        temp.unlink(missing_ok=True)


def cloud_label(vision):
    c=vision.get('cloud') or {}
    count=c.get('requests',0)
    cached=c.get('hits',0)
    status=str(c.get('status'))
    title={'disabled':'已关闭','unconfigured':'未配置','failed':'调用未完成',
           'not_needed':'本次无需调用','no_safe_frame':'未提取到合适的局部图',
           'success':'已使用云端辅助' if count else '复用云端结果'}.get(status,'未使用云端')
    msg=f'{title}  ·  {count} 次请求'
    if cached:msg+=f'  ·  缓存 {cached} 次'
    if record(c.get('usage')).get('total_tokens'):
        msg+='\n'+str(c['usage']['total_tokens'])+' tokens'
    if c.get('region_validated'):msg+='\n已在本机核验接口提示的琴键区域'
    elif c.get('region_confirmed'):msg+='\n接口提示与本地定位区域一致'
    if c.get('reviewed'):msg+='\n'+str(c['reviewed'])+' 处画面提示可在复核页查看'
    if c.get('score_checks'):msg+='\n'+str(c['score_checks'])+' 处乐谱提示'
    if c.get('limit_reached'):msg+='\n达到单次任务请求上限'
    if c.get('reason'):msg+='\n'+str(c['reason'])
    return msg


class Detail(QWidget):
    def __init__(self,window):
        super().__init__()
        self.win=window
        self.folder=None
        self.pages=Pages()
        self.versions=QComboBox()
        self.versions.setFixedSize(149,32)
        self.versions.setAccessibleName('乐谱版本')
        self.versions.currentIndexChanged.connect(self.version)
        self.export=button('导出乐谱',self.save_as,'primary','save')
        self.export.setMinimumWidth(138)
        self.editor=button('在 MuseScore 中编辑',self.edit,'','pen')
        root=box(QVBoxLayout,self,0,0)
        toolbar,tools=card((12,5,12,6),9,'tools',True)
        toolbar.setFixedHeight(48)
        self.toggle_pages=tool('panelLeft','页面缩略图',self.toggle_panels,check=True)
        self.toggle_info=tool('panelRight','乐谱信息',self.toggle_panels,check=True)
        self.focus=tool('focus','专注读谱',self.focus_reading,check=True,text='专注读谱')
        self.toggle_pages.setChecked(True)
        self.toggle_info.setChecked(True)
        tools.addWidget(self.toggle_pages)
        tools.addWidget(vertical_rule())
        tools.addLayout(self.pages.navigation)
        tools.addWidget(vertical_rule())
        tools.addWidget(self.focus)
        tools.addStretch()
        self.version_label=label('版本',14,MUTED)
        tools.addWidget(self.version_label)
        tools.addWidget(self.versions)
        tools.addWidget(vertical_rule())
        self.open_pdf=tool('book','打开 PDF',self.external,text='打开 PDF')
        tools.addWidget(self.open_pdf)
        tools.addWidget(tool('folder','打开结果目录',self.open_dir))
        tools.addWidget(self.toggle_info)
        root.addWidget(toolbar)
        self.notes=()
        self.notice,strip=card((15,3,10,3),10,'completion',True)
        strip.addWidget(label('制谱提示',13,'notice',True))
        self.notice_text=label('',13,INK,wrap=True)
        strip.addWidget(self.notice_text,1)
        self.notice_all=button('',self.show_notices,'plain')
        self.notice_all.setFixedHeight(28)
        strip.addWidget(self.notice_all)
        self.notice_close=tool('close','关闭提示，稍后可从乐谱信息查看',self.dismiss_notice)
        self.notice_close.setFixedSize(28,28)
        strip.addWidget(self.notice_close)
        self.notice.hide()
        root.addWidget(self.notice)
        self.split=QSplitter(Qt.Horizontal)
        self.split.setChildrenCollapsible(False)
        self.split.setHandleWidth(1)
        self.thumbs,left=card(0,0,'side')
        self.thumbs.setMinimumWidth(132)
        self.thumbs.setMaximumWidth(232)
        title,heading=card((11,0,7,0),0,'tools',True)
        title.setFixedHeight(44)
        heading.addWidget(label('页面',14,INK,True))
        heading.addStretch()
        heading.addWidget(tool('close','收起缩略图',self.toggle_pages.click))
        left.addWidget(title)
        left.addWidget(self.pages.list,1)
        self.split.addWidget(self.thumbs)
        self.split.addWidget(self.pages)
        self.inspector,panel=card(0,0,'side')
        self.inspector.setMinimumWidth(256)
        self.inspector.setMaximumWidth(385)
        tabs,tabrow=card((10,0,8,0),6,'tools',True)
        tabs.setFixedHeight(44)
        self.info_tab=button('乐谱信息',lambda:self.expand_info(False),'paneTab')
        self.more=button('识别详情',lambda:self.expand_info(True),'paneTab')
        for b in (self.info_tab,self.more):
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.setFixedHeight(43)
            tabrow.addWidget(b)
        self.info_tab.setChecked(True)
        tabrow.addStretch()
        tabrow.addWidget(tool('close','收起信息栏',self.toggle_info.click))
        panel.addWidget(tabs)
        info,side=card(0,0,'side')
        self.summary,s=card((17,22,17,18),14,'side')
        self.version_name=label('',17,INK,True)
        self.stats=label('',13,MUTED,wrap=True)
        s.addWidget(self.version_name)
        s.addWidget(self.stats)
        self.notice_link=button('',self.show_notices,'plain','info')
        self.notice_link.hide()
        s.addWidget(self.notice_link)
        self.seconds=label()
        self.bars=label()
        self.pages_total=label()
        self.duration_title=label('演奏时长',14,MUTED)
        self.bars_info=label('',13,MUTED,wrap=True)
        s.addSpacing(5)
        s.addLayout(row(self.duration_title,None,self.seconds))
        s.addLayout(row(label('小节数',14,MUTED),None,self.bars))
        s.addLayout(row(label('总页数',14,MUTED),None,self.pages_total))
        s.addWidget(self.bars_info)
        self.sheet_compare=button('核对画面谱',self.open_sheet,'','scores')
        self.sheet_compare.setMinimumHeight(37)
        self.sheet_compare.hide()
        s.addWidget(self.sheet_compare)
        self.match_pdf=button('配对原谱 PDF',self.pair_pdf,'','link',
                              '将同一编配的演奏力度和踏板同步到原谱，新建一份乐谱，保留当前版本。')
        self.match_pdf.setMinimumHeight(37)
        self.match_pdf.hide()
        s.addWidget(self.match_pdf)
        side.addWidget(self.summary)
        self.finger_title=self.section('谱面编辑')
        side.addWidget(self.finger_title)
        self.finger,f=card((17,17,17,21),16,'side')
        self.candidate_text=label('待确认指法',14,MUTED)
        self.candidates=label()
        f.addLayout(row(self.candidate_text,None,self.candidates))
        self.review=button('编辑与复核',self.open_review,'primary','piano')
        self.review.setToolTip('继续本曲的工作稿。修改会自动暂存，生成修订版后在这里查看。')
        self.review.setFixedHeight(42)
        f.addWidget(self.review)
        self.supplement=button('补识别指法',self.repeat,'','refresh')
        self.supplement.setMinimumHeight(37)
        self.supplement.setToolTip('保留现有任务，复用原稿和演奏 MIDI，另建带指法的版本。')
        self.supplement.hide()
        f.addWidget(self.supplement)
        self.inspect=button('速度、调性与疑点',self.open_music,'','music')
        self.inspect.setMinimumHeight(37)
        self.inspect.setToolTip('逐小节查看变速和转调，对比演奏与谱面并核对疑点。')
        f.addWidget(self.inspect)
        self.feedback_button=button('查看回放优化版',self.show_feedback,'','music')
        self.feedback_button.setMinimumHeight(37)
        self.feedback_button.hide()
        f.addWidget(self.feedback_button)
        side.addWidget(self.finger)
        self.key_title=self.section('键盘定位')
        side.addWidget(self.key_title)
        self.key_panel,k=card((17,18,17,18),15,'side')
        self.strip=QLabel()
        self.strip.setAlignment(Qt.AlignCenter)
        self.strip.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Preferred)
        self.strip.setCursor(Qt.PointingHandCursor)
        self.strip.setToolTip('放大查看键位')
        self.strip.mousePressEvent=lambda e:self.zoom_keyboard()
        k.addWidget(self.strip)
        self.cal=label()
        self.rate=label()
        k.addLayout(row(label('可见键域',14,MUTED),None,self.cal))
        k.addLayout(row(label('画面覆盖率',14,MUTED),None,self.rate))
        self.coverage=button('查看区间',self.zoom_keyboard,'','focus')
        k.addWidget(self.coverage)
        side.addWidget(self.key_panel)
        self.simple=label('',13,MUTED,wrap=True)
        self.simple.setContentsMargins(17,14,17,14)
        side.addWidget(self.simple)
        side.addStretch()
        self.extra,details=card((17,18,17,18),14,'side')
        self.retry=button('只重试画面识别',self.repeat,'','refresh')
        self.options=tool('options','高级调整与重新分析',self.advanced)
        self.cloud=label('',13,MUTED,wrap=True)
        self.insight=label('',14,INK,wrap=True)
        self.removed=label('已清理下载视频。需要回看时可在复核页临时取回。',13,MUTED,wrap=True)
        self.music_title=label('演奏复核',16,INK,True)
        self.music_info=label('',14,INK,wrap=True)
        self.rounds=label('',13,MUTED,wrap=True)
        self.rounds.setAccessibleName('各轮回放核验结果')
        self.visual_title=label('画面识别',16,INK,True)
        self.sheet_title=label('画面五线谱',16,INK,True)
        self.sheet_summary=label('',14,INK,wrap=True)
        self.bars_title=label('瀑布流',16,INK,True)
        self.bars_summary=label('',14,INK,wrap=True)
        self.bars_score=button('单独用音条制谱',self.import_bars,'','music',
                               '用音条 MIDI 另建乐谱，保留原谱和修改记录')
        self.bars_adjust=button('重新校准音条',self.adjust_bars,'','options')
        details.addWidget(self.music_title)
        details.addWidget(self.music_info)
        details.addWidget(self.rounds)
        details.addWidget(self.sheet_title)
        details.addWidget(self.sheet_summary)
        for item in (self.bars_title,self.bars_summary,self.bars_score,self.bars_adjust):
            details.addWidget(item)
        details.addWidget(self.visual_title)
        details.addWidget(self.insight)
        details.addWidget(self.removed)
        details.addLayout(row((self.retry,1),self.options,gap=5))
        self.cloud_line=divider()
        self.cloud_title=label('云端辅助',15,INK,True)
        details.addWidget(self.cloud_line)
        details.addWidget(self.cloud_title)
        details.addWidget(self.cloud)
        details.addStretch()
        self.sidewrap=QStackedWidget()
        for widget in (info,self.extra):
            area=scroll(widget)
            widget.setObjectName('side')
            self.sidewrap.addWidget(area)
        panel.addWidget(self.sidewrap,1)
        self.split.addWidget(self.inspector)
        for i in range(3):self.split.setStretchFactor(i,1 if i==1 else 0)
        self.split.setSizes([171,970,298])
        root.addWidget(self.split,1)
        self.piano=KeyboardDock(window.transport)
        self.piano.hide()
        self.piano.keys.pressed.connect(self.play_key)
        root.addWidget(self.piano)
        footer,status=card((14,0,14,0),14,'strip',True)
        footer.setFixedHeight(35)
        self.status=label('',13,MUTED)
        self.desc=ElidedLabel(13,False)
        self.single=label('单页视图',13,MUTED)
        self.follow_button=tool('locate','回到播放位置，恢复自动跟谱',window.transport.resume_follow)
        self.follow_button.setFixedHeight(28)
        self.follow_button.hide()
        status.addWidget(self.status)
        status.addWidget(self.follow_button)
        status.addWidget(vertical_rule(18))
        status.addWidget(self.desc,1)
        status.addWidget(self.single)
        root.addWidget(footer)
        self.pages.changed.connect(self.update_page)
        self.pan_system=None
        self.pages.browsed.connect(self.browse_page)
        self.pages.edit_at.connect(self.edit_at)
        self.pages.pointed.connect(self.point_at)
        for key,step in (Qt.Key_PageUp,-1),(Qt.Key_PageDown,1):
            QShortcut(QKeySequence(key),self,activated=lambda delta=step:self.pages.turn(delta))
        self.print_index=None
        self.index_task=QTimer(self)
        self.index_task.setSingleShot(True)
        self.index_task.timeout.connect(self.prepare_index)
        self.pending_index=None
        self.preload_page=0
        self.restore_panels=(True,True)

    def section(self,text):
        frame,layout=card((17,0,17,0),0,'section',True)
        frame.setFixedHeight(40)
        layout.addWidget(label(text,14,INK,True))
        return frame

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.piano.fit(self.height())
        small=self.width()<1080
        self.focus.setText('' if small else '  专注读谱')
        self.open_pdf.setText('' if small else '  打开 PDF')
        self.version_label.setVisible(not small)
        self.versions.setFixedWidth(127 if small else 149)

    def expand_info(self,show=True):
        self.sidewrap.setCurrentIndex(1 if show else 0)
        (self.more if show else self.info_tab).setChecked(True)

    def toggle_panels(self):
        pages,info=self.toggle_pages.isChecked(),self.toggle_info.isChecked()
        self.thumbs.setVisible(pages)
        self.inspector.setVisible(info)
        self.focus.setChecked(not (pages or info))
        if pages or info:self.restore_panels=pages,info
        self.pages.schedule_previews()

    def focus_reading(self):
        pages,info=(False,False) if self.focus.isChecked() else self.restore_panels
        self.toggle_pages.setChecked(pages)
        self.toggle_info.setChecked(info)
        self.toggle_panels()

    def update_page(self,page,total):
        self.status.setText(f'第 {page} 页，共 {total} 页')
        self.pages_total.setText(str(total))

    def browse_page(self,turned):
        tr=self.win.transport
        marker=self.pages.marker
        if tr.page is not self or not tr.line or (not marker and (not tr.run or not turned)):return
        self.pan_system=None
        if marker and self.pages.page==marker[0]:
            if turned:
                # Selecting the highlighted page reattaches the view, not the clock.
                tr.resume_follow()
                return
            self.pan_system=marker[0],marker[1][2]
        tr.set_browsing(True)

    def set_notices(self,notes,*,announce):
        self.notes=notes
        count=len(notes)
        self.notice_text.setText(notes[0] if count else '')
        self.notice_all.setText(f'查看全部（{count}）')
        self.notice_all.setVisible(count>1)
        self.notice_link.setText(f'  制谱提示（{count}）')
        self.notice_link.setToolTip('\n'.join(notes))
        self.notice_link.setVisible(bool(notes and not announce))
        self.notice.setVisible(bool(notes and announce))

    def dismiss_notice(self):
        self.notice.hide()
        self.notice_link.setVisible(bool(self.notes))

    def show_notices(self):
        if not self.notes:return
        dlg=QDialog(self)
        dlg.setWindowTitle('制谱提示')
        dlg.setFixedWidth(478)
        body=box(QVBoxLayout,dlg,22,15)
        body.addWidget(label('乐谱已生成',18,INK,True))
        for i,note in enumerate(self.notes,1):
            number=label(str(i),14,'notice',True)
            number.setFixedWidth(16)
            number.setAlignment(Qt.AlignTop|Qt.AlignHCenter)
            text=label(note,14,wrap=True)
            text.setFixedWidth(dlg.width()-44-number.width()-12)
            text.setFixedHeight(text.heightForWidth(text.width()))
            body.addLayout(row(number,text,gap=12))
        body.addLayout(row(None,button('知道了',dlg.accept,'primary')))
        dlg.setFixedHeight(body.sizeHint().height())
        dlg.exec()
        dlg.deleteLater()

    def load(self,folder,keep=False,*,notices=None):
        from fingering.review import pitch_name
        folder=Path(folder).resolve()
        meta=project_details(folder)
        if not record(meta.get('score')) or not (folder/'score.pdf').is_file():
            raise ValueError('此目录还没有生成可读的原稿，请选择含 run.json 的完整任务。')
        from .sheetreview import edition,summary
        is_pdf=meta.get('mode')=='pdf'
        sheet_info,sheet_stem=edition(folder,meta)
        try:
            report=summary(sheet_info)
        except (AttributeError,IndexError,KeyError,TypeError,ValueError,OverflowError):
            report='画面识谱记录不完整，已停用跨版本定位。'
            sheet_info,sheet_stem=dict(status='fallback',reason=report),None
        matched=record(sheet_info.get('performance')).get('status')=='matched'
        primary=('演奏校准版' if matched else 'PDF 识谱版') if is_pdf else '画面识谱版' if meta.get('sheet_only') else '音条原稿' if meta.get('visual_only') else (
            '演奏原稿' if sheet_stem else '无指法原稿')
        versions=[(primary,folder/'score')]
        if sheet_stem and not meta.get('sheet_only'):
            versions.append(('画面识谱版',sheet_stem))
            for i,f in enumerate(sorted(sheet_stem.parent.glob('revisions/*/score.pdf'))):
                if (f.parent/'result.json').is_file():versions.append((f'画面修订版 {i+1}',f.with_suffix('')))
        feedback_info={}
        feedback_stem=folder/'feedback/score'
        info=load_json(folder/'feedback/result.json',{})
        if isinstance(info,dict) and info.get('status')=='improved' and info.get('schema')==1:
            from scoreedit import matching_feedback
            if (all(feedback_stem.with_suffix(ext).is_file() for ext in ('.pdf','.mscz','.musicxml','.mid'))
                    and isinstance(info.get('accepted'),list)
                    and type(info.get('improvement_pct')) in (float,int)
                    and matching_feedback(folder,info)):
                versions.append(('回放优化版',feedback_stem))
                feedback_info=info
        if (folder/'fingering_draft.pdf').is_file():
            versions.append(('指法候选',folder/'fingering_draft'))
        for i,f in enumerate(sorted((folder/'confirmed').glob('*/fingering.pdf'))):
            versions.append((f'确认版 {i+1}',f.with_suffix('')))
        revised=sorted(p.parent/'score.pdf' for p in (folder/'revisions').glob('*/result.json')
                       if (p.parent/'score.pdf').is_file())
        for i,f in enumerate(revised):
            versions.append((f'修订版 {i+1}',f.with_suffix('')))
        previous=(self.versions.currentData() if keep and folder==self.folder
                  else self.win.transport.saved_versions.get(folder))
        # A secondary optical reading never silently displaces the user's audio
        # work, including when the recording and the printed version differ.
        default=next(i for i in range(len(versions)-1,-1,-1)
                     if not versions[i][1].is_relative_to(folder/'scorevideo'))
        wanted=next((i for i,(_,p) in enumerate(versions) if str(p)==previous),default)
        # Do not swap the document or any action targets until a PDF opens.
        try:
            self.pages.load(versions[wanted][1].with_suffix('.pdf'),keep=keep)
        except (ValueError,OSError,RuntimeError):
            if not wanted or keep:raise
            self.pages.load(versions[0][1].with_suffix('.pdf'))
            wanted=0
            notices=('所选版本的 PDF 无法打开，已显示原稿。其他版本仍保留。',)+tuple(
                completion_notes(meta) if notices is None else notices)
        self.sheet_info,self.sheet_stem=sheet_info,sheet_stem
        self.feedback_info,self.feedback_stem=feedback_info,feedback_stem
        self.sheet_compare.setVisible(bool(self.sheet_stem))
        issues=self.sheet_info.get('issues',0)+self.sheet_info.get('skipped',0)
        self.sheet_compare.setText(('  核对原 PDF' if is_pdf else '  核对画面谱')+(f' · {issues} 处疑点' if issues else ''))
        self.sheet_title.setText('PDF 识谱' if is_pdf else '画面五线谱')
        self.match_pdf.setVisible(bool(self.sheet_stem if is_pdf else _has_performance(folder,meta)))
        self.match_pdf.setText('  配对演奏 MIDI' if is_pdf else '  配对原谱 PDF')
        for w in (self.cloud_title,self.cloud_line,self.cloud,self.visual_title,self.insight):
            w.setVisible(not is_pdf)
        self.sheet_title.setVisible(bool(report))
        self.sheet_summary.setVisible(bool(report))
        self.sheet_summary.setText(report)
        if not keep or folder!=self.folder or notices is not None:
            self.set_notices(completion_notes(meta) if notices is None else notices,announce=notices is not None)
        self.folder=folder
        self.meta=meta
        self.versions.blockSignals(True)
        self.versions.clear()
        for text,stem in versions:self.versions.addItem(text,str(stem))
        self.versions.setCurrentIndex(wanted)
        self.versions.blockSignals(False)
        self.version(loaded=True)
        self.stats.setText(origin_of(meta)+'    ·    '+date_of(meta))
        scene=meta.get('scene') or {}
        from_screen=meta.get('visual_only') or meta.get('sheet_only')
        duration=meta.get('audio_seconds') or (scene.get('duration_s') if from_screen else None)
        self.seconds.setText(display_time(duration) if duration else '—')
        self.duration_title.setText('视频时长' if from_screen else '演奏时长')
        if is_pdf:
            self.duration_title.setText('原 PDF 页数')
            self.seconds.setText(str(record(self.sheet_info.get('stats')).get('pages','—')))
        bars=meta.get('waterfall') or {}
        n=bars.get('events',0)
        self.bars_info.setVisible(bool(n))
        self.bars_info.setText(f"音条 {n} 个"+(' · 直接制谱' if meta.get('visual_only') else
                                f" · 音画匹配 {bars.get('matched',0)} 次"))
        detail=bars.get('reason','')
        if bars.get('status')=='aligned':
            detail=f"音条 {n} 个，匹配 {bars.get('matched',0)} 次。保留演奏力度与踏板。"
            if bars.get('additions') or bars.get('repeats'):
                detail+=f"\n可能漏音 {bars.get('additions',0)} 处，同音连击 {bars.get('repeats',0)} 处。请在「速度、调性与疑点」核对。"
        elif meta.get('visual_only'):
            detail=f"按 {n} 个音条制谱。回放力度 {bars.get('default_velocity',72)}，未推测踏板。"
        if bars.get('unplaced'):
            detail+=f"\n另有 {bars['unplaced']} 个音条未能确定八度，已留出。"
        for widget in (self.bars_title,self.bars_summary):widget.setVisible(bool(detail))
        self.bars_summary.setText(detail)
        self.bars_score.setVisible(bool(n and not meta.get('visual_only') and (folder/'waterfall/visual.mid').is_file()))
        self.bars_adjust.setVisible(bool(bars and not meta.get('video_removed') and
            scene.get('video')==meta.get('source') and Path(scene.get('video') or '').is_file()))
        v=meta.get('vision') or {}
        self.keyboard=folder/'vision/keyboard.jpg'
        has_keys=self.keyboard.is_file()
        can_review=(folder/'score.musicxml').is_file() and editable_layout(meta['score'])
        for w in (self.key_panel,self.key_title):w.setVisible(has_keys)
        for w in (self.finger,self.finger_title,self.review):w.setVisible(can_review)
        self.simple.setVisible(not can_review)
        if has_keys:
            self.strip.setPixmap(QPixmap(str(self.keyboard)).scaledToWidth(253,Qt.SmoothTransformation))
        rng=v.get('white_range')
        self.cal.setText(f'{pitch_name(rng[0])} – {pitch_name(rng[1])}' if rng else '—')
        self.rate.setText(f"{v['usable_frames']/v['frames']:.1%}" if v.get('frames') and 'usable_frames' in v else '—')
        if v.get('status')=='ready':
            sync=v.get('alignment') or {}
            hands=v.get('mediapipe') or {}
            note=f"{v.get('white_keys',52)} 个白键 · {sync.get('matched',0)} 次音画匹配\n"
            n=v.get('candidates',0)
            total=(meta.get('performance') or {}).get('note_ons',0)
            note+=f"{n} 处指法候选"+(f" · 覆盖 {n/total:.1%}" if total else '')
            if hands.get('status')=='ready':
                note+=f"\n指尖复核新增 {hands.get('mapped_added',0)} 处，冲突留空 {hands.get('deferred',0)} 处。"
            elif hands.get('status') in ('cropped','fallback','no_hands','fast'):
                note+='\n'+dict(cropped='画面裁切过窄，未复核指尖。',fallback='指尖复核未完成，保留原候选。',
                                no_hands='未跟踪到手部，保留原候选。',fast='快速模式，已跳过指尖复核。')[hands['status']]
            self.insight.setText(note)
        elif v:
            self.insight.setText(v.get('reason','画面尚未分析完，当前显示已生成的原稿。'))
        elif meta.get('sheet_only'):
            self.insight.setText('仅有画面谱，没有可核对的实演指法。' if self.sheet_info.get('fingers_requested')
                                 else '本次未开启指法识别。')
        elif scene.get('hands') in ('absent','static'):
            self.insight.setText('抽样未见手部演奏动作，已跳过全片手部跟踪。')
        elif scene.get('hands')=='off':
            self.insight.setText('本次未开启指法识别。')
        else:
            self.insight.setText('如需还原演奏指法，请从首页导入视频，或将同次录像与 MIDI 配对。')
        self.simple.setText(self.insight.text() if can_review else '请在 MuseScore 中编辑这份乐谱。')
        from pipeline import VIDEO
        video=project_video(meta)
        supplement=(not v and not meta.get('sheet_only') and can_review and meta.get('status')=='complete' and
                    meta.get('mode') in ('media','midi') and video.suffix.lower() in VIDEO and
                    (can_fetch(meta) or video.is_file()))
        self.supplement.setVisible(bool(supplement))
        self.supplement.setText('取回视频并补识别指法' if supplement and can_fetch(meta) else '补识别指法')
        self.removed.setVisible(bool(meta.get('video_removed')))
        self.removed.setText('已清理下载视频，可在「核对画面谱」查看保留的谱行。'
                             if meta.get('sheet_only') else
                             '临时音轨已清理。补识别指法时会重新获取录像并核对音轨。'
                             if (meta.get('origin') or {}).get('audio_only') else
                             '已清理下载视频。需要回看时可在复核页临时取回。')
        music=meta.get('music') or {}
        ready=music.get('status')=='ready' and (folder/'analysis/musical.json').is_file()
        self.music_title.setVisible(bool(music))
        self.rounds.hide()
        self.music_info.setVisible(bool(music))
        self.visual_title.setVisible(bool(v or scene))
        self.insight.setVisible(bool(v or scene))
        if ready:
            try:
                self.music_summary(folder,meta,music)
            except (AttributeError,IndexError,KeyError,TypeError,ValueError,OverflowError):
                ready=False
                self.rounds.hide()
                self.music_info.setText('速度与调性记录不完整，仍可查看原稿。')
        elif music:
            self.music_info.setText('已保留原始排版。'+music.get('reason',''))
        self.music_ready=ready
        self.inspect.setVisible(ready)
        self.more.setVisible(bool(v or scene or music or self.sheet_info))
        if not keep or not (v or scene or music or self.sheet_info):self.expand_info(False)
        self.retry.setVisible(bool(v) and meta.get('status')!='running')
        missing=meta.get('video_removed') or (v and not Path(v.get('video') or '').is_file())
        self.retry.setText('  重新下载并分析画面' if missing and can_fetch(meta) else '  只重试画面识别')
        self.options.setVisible(not self.retry.isHidden() and not missing)
        self.cloud.setText(cloud_label(v if v.get('cloud') else meta))
        self.work_state()

    def music_summary(self,folder,meta,music):
        bpm=music['clock']
        span=f"{bpm['minimum']:.1f} – {bpm['maximum']:.1f}" if bpm['minimum']!=bpm['maximum'] else f"{bpm['minimum']:.1f}"
        text=f"{span} BPM  ·  {len(music['keys'])} 个调性段\n{music['issues']} 处乐谱疑点"
        timing=music.get('timing_check') or {}
        if timing.get('status')=='ready' and timing.get('tracked'):
            text+=f"\n回放起音中位偏差 {timing['median_ms']:g} 毫秒"
            moved=timing['early']+timing['late']
            if moved:text+=f"\n{moved} 次超过 {timing['limit_ms']} 毫秒"
        if music.get('ending'):
            text+=f"\n末尾延长记号已按演奏校准至 {music['ending']['held_s']:.2f} 秒"
        compare=meta.get('comparison') or {}
        if compare:
            text+=f"\n两次转录有 {compare['matched']} 处起音一致"
            if compare.get('comparison')!='ready':text+='\n辅助模型未启用'
        feedback=meta.get('feedback') or {}
        if self.feedback_info:
            info=self.feedback_info
            text+=f"\n回放核验 {len(info.get('trials',[]))} 轮 · 综合误差下降 {info['improvement_pct']:g}%"
            text+=f"\n优化版保留 {len(info['accepted'])} 处调整"
        elif feedback.get('status')=='unchanged':
            text+='\n已核验回放，保留原稿'
        elif feedback.get('reason'):
            text+='\n'+feedback['reason']
        report=self.feedback_info
        if not report and feedback.get('status')=='unchanged':
            report=load_json(folder/'analysis/feedback.json',{})
        if isinstance(report,dict) and report.get('trials'):
            results,why=[],[]
            for trial in report['trials']:
                what='音符' if trial['stage']=='notes' else '力度'
                state='保留' if trial['accepted'] else '回退'
                title=f"第 {trial['round']} 轮  ·  {what} {trial['attempted']} 处  ·  {state}"
                results.append(title)
                reason=trial.get('reason') or ('每处和全曲均有改善' if trial['accepted'] else '未通过局部或全曲核验')
                why.append(title+'\n'+reason)
            self.rounds.setText('\n'.join(results))
            source='内置钢琴' if report.get('renderer')=='piano' else 'MuseScore'
            explanation=(f'本次用{source}回放，与原音对比音高频谱、起音和相对音量。'
                         '误差下降比例仅反映与原音的接近程度。')
            self.rounds.setToolTip('\n\n'.join(why+[explanation]))
            self.rounds.show()
        self.music_info.setText(text)

    def work_state(self):
        is_sheet=self.work_folder!=self.folder
        info=self.sheet_info.get('score') if is_sheet else self.meta['score']
        if self.stem.parent.parent.name=='revisions':
            info=record(load_json(self.stem.parent/'result.json')) or info
        self.bars.setText(str((info or {}).get('bars','—')))
        if self.sheet_stem:
            self.inspect.setVisible(not is_sheet and self.music_ready)
            self.feedback_button.setVisible(not is_sheet and bool(self.feedback_info))
            self.review.setToolTip('画面谱单独保存修改和修订版。' if is_sheet else '继续本曲的工作稿。修改会自动暂存。')
        if self.win.review_page and self.win.review_page.folder==self.work_folder:
            self.candidate_text.setText('待确认指法' if self.win.review_page.model.has_video else
                                        '画面工作稿' if is_sheet else '工作稿')
            self.update_draft(self.win.review_page.model)
            return
        estimate=record(self.meta.get('vision')).get('candidates')
        has_video,edited,pending=draft_summary(self.work_folder,estimate)
        self.review.setText('  继续编辑与复核' if edited else '  编辑与复核')
        self.candidate_text.setText('待确认指法' if has_video else '画面工作稿' if is_sheet else '工作稿')
        self.candidates.setText(f'{pending} 处' if has_video else ('已暂存' if edited else '可编辑'))

    def version(self,*args,loaded=False):
        stem=Path(self.versions.currentData())
        if not loaded:
            try:self.pages.load(stem.with_suffix('.pdf'),True)
            except (ValueError,OSError,RuntimeError) as exc:
                self.versions.blockSignals(True)
                self.versions.setCurrentIndex(self.versions.findData(str(self.stem)))
                self.versions.blockSignals(False)
                warning(self,exc,'无法打开此版本')
                return
        self.stem=stem
        self.work_folder=(self.folder/'scorevideo' if stem.is_relative_to(self.folder/'scorevideo')
                          else self.folder)
        self.print_index=self.pending_index=None
        self.preload_page=self.pages.page
        self.unmapped=False
        self.index_task.start(100)
        self.piano.keys.highlight(None)
        if self.win.transport.page is self:self.win.transport.attach(self,refresh=True)
        self.editor.setEnabled(stem.with_suffix('.mscz').is_file())
        self.version_name.setText(self.versions.currentText())
        status='保留演奏音符与原始排版'
        if stem.parent!=self.folder and stem.name=='score':
            status='修订版 · 已包含生成时的谱面修改和确认指法'
            self.editor.setToolTip('打开此版本的工程。外部编辑不会回写到本机工作稿。')
        else:
            self.editor.setToolTip('在 MuseScore 中打开当前版本')
        selected=stem==self.feedback_stem
        self.feedback_button.setVisible(bool(self.feedback_info))
        if self.feedback_info:
            count=len(self.feedback_info['accepted'])
            self.feedback_button.setText('  应用优化到工作稿' if selected else f'  查看回放优化版 · {count} 处')
            self.feedback_button.setToolTip('合并到工作稿后可以撤销，已编辑的小节会跳过。' if selected else
                                            '查看经过原音轨与乐谱回放对照的独立副本。')
            if selected:
                status=f"回放综合误差下降 {self.feedback_info['improvement_pct']:g}% · {count} 处调整，原稿独立保留"
        if self.stem.name=='fingering_draft':status='指法候选，尚未校对'
        if self.stem.name=='fingering':status='确认版 · 仅包含你采纳的指法'
        if self.stem==self.sheet_stem:
            status='画面识谱 · 待核对'
            if self.meta.get('mode')=='pdf':
                perf=record(self.sheet_info.get('performance'))
                status='PDF 识谱 · 按谱回放'
                if perf.get('status')=='matched':
                    status=f"原谱节奏 · 已校准 {perf['matched']} 处力度"
                    if perf['pedals']:status+=f"、{perf['pedals']} 段踏板"
            elif self.meta.get('sheet_only'):status+=' · 仅按谱回放'
            elif self.sheet_info.get('clock_source')=='audio':status+=' · 跟随演奏速度'
            elif self.sheet_info.get('clock_source')=='waterfall':status+=' · 跟随音条速度'
            if self.sheet_info.get('fingers'):status+=f" · {self.sheet_info['fingers']} 处印刷指法候选"
        if not loaded:self.work_state()
        self.desc.setText(status)

    def open_sheet(self):
        if not self.sheet_stem:return
        self.win.transport.pause()
        from .sheetreview import SheetReview
        try:
            dlg=SheetReview(self)
            if dlg.exec()!=QDialog.Accepted or dlg.target is None:return
            stem,index=dlg.target
            choice=self.versions.findData(str(stem))
            if choice<0:return
            self.versions.setCurrentIndex(choice)
            tr=self.win.transport
            if self.stem==stem and tr.line and 0<=index<len(tr.line.bars):
                tr.seek(tr.line.bar_entry(index))
        except (OSError,ValueError,RuntimeError,TypeError,IndexError,KeyError) as exc:
            warning(self,exc,'无法核对原 PDF' if self.meta.get('mode')=='pdf' else '无法核对画面谱')

    def pair_pdf(self):
        from .pdfpair import choose
        try:
            choice=choose(self)
            if choice:
                source,mid=choice
                self.win.submit([str(source)],reference_midi=str(mid),title=self.meta.get('title') or source.stem)
        except (OSError,ValueError) as exc:
            warning(self,exc,'无法配对原谱和演奏')

    def zoom_keyboard(self):
        from .coverage import Coverage
        Coverage(self,self.folder,self.meta.get('vision') or {}).exec()

    def edit(self):
        from engine import executable
        from engrave import editor_environment
        from editor_location import launch_editor
        try:
            launch_editor(executable('musescore'),self.stem.with_suffix('.mscz'),editor_environment())
        except (ValueError,OSError) as ex:
            warning(self,ex)
    def external(self):open_file(self.stem.with_suffix('.pdf'),self)
    def open_dir(self):open_file(self.folder,self)
    def save_as(self):
        menu=QMenu(self)
        folder=self.folder
        original=self.meta.get('source')
        name=self.meta['title']
        label=self.versions.currentText()
        revised=self.stem.parent!=self.folder and self.stem.name=='score'
        items=[('PDF 打印谱',self.stem.with_suffix('.pdf')),
               ('MuseScore 工程',self.stem.with_suffix('.mscz')),
               ('MusicXML 交换谱',self.stem.with_suffix('.musicxml')),
               ('识谱 MIDI' if self.stem==self.sheet_stem and self.meta.get('mode')=='pdf' else
                '画面谱 MIDI' if self.stem==self.sheet_stem else
                '优化 MIDI' if self.stem==self.feedback_stem else '修订 MIDI' if revised else '制谱 MIDI',
                self.stem.with_suffix('.mid') if revised else self.folder/'score.mid'),
               ('音条 MIDI' if self.meta.get('visual_only') else '原始演奏 MIDI',self.folder/'performance.mid')]
        if not self.meta.get('visual_only'):
            items.append(('音条 MIDI',self.folder/'waterfall/visual.mid'))
        choices={menu.addAction(k):(k,p) for k,p in items if p.is_file()}
        sel=menu.exec(self.export.mapToGlobal(self.export.rect().bottomLeft()))
        if sel not in choices:return
        caption,file=choices[sel]
        title=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',name)[:70]
        version=caption if file.suffix=='.mid' else label
        dst=QFileDialog.getSaveFileName(self,'导出 '+caption,title+' - '+version+file.suffix,caption+' (*'+file.suffix+')')[0]
        if dst:
            dest=Path(dst)
            if dest.suffix.lower()!=file.suffix:
                dest=dest.with_suffix(file.suffix)
                if dest.exists() and not question(self,'文件已存在','使用导出的文件替换同名副本？'):return
            try:
                target=dest.resolve()
                if target.is_relative_to(folder) or (original and target==Path(original).resolve()):
                    return warning(self,'为保留任务和导入原件，请选择其他导出位置。')
                copy_export(file,dest)
                self.win.statusBar().showMessage('已导出到 '+str(dest),5500)
            except (OSError,ValueError,RuntimeError) as ex:
                warning(self,ex)
    def import_bars(self):
        from engine import fingerprint
        path=self.folder/'waterfall/visual.mid'
        if (not path.is_file() or not path.resolve().is_relative_to(self.folder)
                or fingerprint(path)!=self.meta['waterfall'].get('sha256')):
            return warning(self,'音条 MIDI 已更改或移走，请重新导入视频。')
        self.win.submit([str(path)],title=self.meta['title']+' · 音条版',vision=False,waterfall=False)

    def adjust_bars(self):
        from .waterfall import calibrate
        calibrate(self.win,Path(self.meta['source']))

    def repeat(self):
        self.win.submit([str(self.folder)],action='retry')
    def advanced(self):
        from .adjust import Adjust
        folder=self.folder
        video=project_video(self.meta)
        if not video.is_file():
            return warning(self,'找不到原始视频。请恢复原文件或重新导入。')
        dlg=Adjust(self,video)
        if dlg.exec()==QDialog.Accepted:
            self.win.submit([str(folder)],action='retry',**dlg.options)
    def update_draft(self,model):
        if model.folder!=self.work_folder:return
        if model.has_video:
            pending=sum(1 for uid,r in model.rows_by_id.items()
                        if r.get('finger') and uid in model.notes and model.choice(uid) is None)
            self.candidates.setText(f'{pending} 处')
        else:
            self.candidates.setText('已暂存' if model.modified else '可编辑')
        self.review.setText('  继续编辑与复核' if model.modified else '  编辑与复核')

    def show_feedback(self):
        if self.stem!=self.feedback_stem:
            index=self.versions.findData(str(self.feedback_stem))
            if index>=0:self.versions.setCurrentIndex(index)
            return
        self.open_review()
        page=self.win.review_page
        if not page or page.folder!=self.folder or page.busy_export:return
        try:
            count,conflicts=page.model.apply_feedback(preview=True)
            if conflicts:
                note='第 '+'、'.join(conflicts)+' 小节已有编辑，保留原状。'
                if not count:
                    page.notice.setText(note)
                    return
                if not question(page,'保留已有编辑',note+f'只应用其余 {count} 个小节的调整？'):
                    return
            if not count:
                page.notice.setText('工作稿已包含这些回放调整。')
                return
            uid=page.model.apply_feedback(skip_conflicts=bool(conflicts))
        except (OSError,ValueError,KeyError,IndexError,TypeError,RuntimeError) as exc:
            return warning(page,exc,'未应用回放优化')
        page.set_filter(3,page.note_tab,uid)
        self.win.transport.edited(page,uid)
        page.notice.setText(f'已应用 {count} 个小节的调整，按 Ctrl+Z 撤销。')
        page.sheet.setFocus()

    def open_music(self):
        self.win.transport.pause()
        from .musicreview import MusicReview
        from engine import fingerprint
        plan=load_json(self.folder/'analysis/musical.json',{})
        try:
            if not record(plan).get('bars') or plan.get('xml_sha256')!=fingerprint(self.folder/'score.musicxml'):
                return warning(self,'原始乐谱已更改或复核数据不可用，请重新制谱。')
            dlg=MusicReview(self,self.folder,plan)
            if dlg.exec()!=QDialog.Accepted or dlg.target is None:return
        except (OSError,AttributeError,IndexError,KeyError,TypeError,ValueError,OverflowError) as exc:
            return warning(self,exc,'无法读取复核记录')
        if dlg.target=='midi':
            self.win.submit([str(dlg.new_midi)],title=self.meta.get('title','乐谱')+' · 音符修正')
            return
        index,uid=dlg.target
        self.open_review()
        page=self.win.review_page
        if not page or page.model.folder!=self.folder:return
        if uid in page.model.notes and page.model.notes[uid].bar==index:
            page.set_filter(3,page.note_tab,uid)
            self.win.transport.point(uid,listen=False)
        else:
            page.show_editor()
            page.jump(index)
        page.sheet.setFocus()

    def open_review(self):
        self.win.show_review()

    def play_key(self,midi,shift=False):
        self.win.transport.player.preview([midi],12.)

    def prepare_index(self):
        """Let the first bitmap paint first, then index one PDF page per turn."""
        tr=self.win.transport
        if (self.unmapped or self.pages.doc is None or tr.page is not self
                or not tr.line):return
        try:
            if self.print_index is None:
                from .sheet import ScoreIndex
                if self.pending_index is None:
                    self.pending_index=ScoreIndex(self.pages.doc,self.stem.with_suffix('.musicxml'),defer=True)
                else:
                    self.pending_index.advance()
                    if self.pending_index.ready:
                        self.print_index,self.pending_index=self.pending_index,None
                self.index_task.start(6)
                return
            self.print_index.load_page(self.preload_page)
            if tr.run:
                tr.last_marker=None
        except (OSError,ValueError,IndexError,RuntimeError,ParseError):
            self.unmapped=True
            self.pending_index=None

    def notation_index(self):
        if self.unmapped:return None
        if self.print_index is None:
            from .sheet import ScoreIndex
            try:
                self.print_index=(self.pending_index.finish() if self.pending_index is not None else
                                  ScoreIndex(self.pages.doc,self.stem.with_suffix('.musicxml')))
                self.pending_index=None
            except (OSError,ValueError,IndexError,RuntimeError,ParseError):
                self.unmapped=True
        return self.print_index

    def point_at(self,fx,fy):
        tr=self.win.transport
        if tr.page is not self or not tr.line:return
        idx=self.notation_index()
        if not idx:return
        try:uid,bar=idx.hit(self.pages.page,fx,fy)
        except (OSError,ValueError,IndexError,RuntimeError):return
        if uid is not None and uid in tr.line.pitches:
            tr.point(uid)
            self.piano.keys.highlight(tr.line.pitches[uid])
            self.cursor_at((uid,),bar,paused=True)
        elif bar is not None and bar<len(tr.line.bars):
            tr.seek(tr.line.bar_entry(bar))

    def cursor_at(self,cue,bar=0,paused=False):
        if cue is None:
            self.pan_system=None
            self.pages.clear_marker()
            return
        if not paused and self.print_index is None and self.index_task.isActive():
            return
        idx=self.notation_index()
        if not idx or not 0<=bar<len(idx.printed):return
        rect=idx.printed[bar]
        tr=self.win.transport
        w,h=idx.pages[rect.page]
        row_top=(rect.top-rect.space)/h
        if tr.browsing:
            # A pan only holds the current system. A deliberate page turn holds
            # the chosen page until the playhead reaches it or the reader returns.
            if self.pan_system is not None:
                page,origin=self.pan_system
                rejoin=rect.page!=page or abs(origin-row_top)>rect.space/h
            else:
                rejoin=rect.page==self.pages.page
            if rejoin:tr.set_browsing(False)
        if not tr.browsing:self.pan_system=None
        try:idx.load_page(rect.page)
        except (OSError,ValueError,IndexError,RuntimeError):
            self.unmapped=True
            return
        if not paused and rect.page+1<len(idx.pages) and rect.page+1 not in idx.loaded:
            if not self.index_task.isActive():
                self.preload_page=rect.page+1
                self.index_task.start(330)
        point=next((idx.positions[u][2] for u in cue if u in idx.positions and idx.positions[u][0]==rect),None)
        if not point and self.pages.marker and self.pages.marker[0]==rect.page:
            previous=self.pages.marker[1]
            if rect.left<=previous[0]*w<=rect.right and abs(previous[2]-row_top)<rect.space/h:
                self.pages.show_cursor(*self.pages.marker,follow=not tr.browsing)
                return
        x,y=point or (rect.left+rect.space,-1)
        self.pages.show_cursor(rect.page,(x/w,y/h,row_top,
                                         (rect.bottom+rect.space)/h,rect.space/h),
                                follow=not tr.browsing)

    def edit_at(self,fx,fy):
        if self.review.isHidden():return
        try:
            idx=self.notation_index()
            if not idx:raise ValueError('无法映射')
            uid,bar=idx.hit(self.pages.page,fx,fy)
            if bar is None:return
            if uid is not None and self.stem.name=='score' and self.stem.parent!=self.work_folder:
                # Printed revisions have their own order, including new rests.
                info=load_json(self.stem.parent/'result.json',{})
                ids=info.get('note_ids',[])
                uid=ids[uid] if uid<len(ids) else None
        except (OSError,ValueError,IndexError,RuntimeError):
            self.win.statusBar().showMessage('当前排版无法定位，请从“编辑与复核”选择小节。',4800)
            return
        self.open_review()
        page=self.win.review_page
        if not page or page.folder!=self.work_folder:return
        if uid in page.model.notes and page.model.notes[uid].bar==bar:
            page.set_filter(3,page.note_tab,uid)
            self.win.transport.point(uid,listen=False)
        else:
            page.show_editor()
            page.jump(bar)
            page.notice.setText('已定位到工作稿中的小节，请在谱面点选音符。')
        page.sheet.setFocus()
