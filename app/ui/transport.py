"""One set of transport controls for printed versions and the current working copy."""
from PySide6.QtCore import Qt, QTimer, Signal, QRectF, QPointF, QTime, QEvent
from PySide6.QtGui import QPainter, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import QSlider, QMenu, QSpinBox, QWidgetAction, QTimeEdit
from .common import *
from .piano import preferences, DEFAULTS
from pianoplayer import Player, Timeline
from soundfonts import BASIC, Library


def time_text(seconds):
    minutes,seconds=divmod(int(seconds),60)
    return f'{minutes:02d}:{seconds:02d}'


class Seekbar(QSlider):
    """Absolute click and drag. Programmatic updates never issue seek requests."""
    start=Signal()
    scrub=Signal(int)
    finish=Signal(int)
    abandoned=Signal()
    def __init__(self):
        super().__init__(Qt.Horizontal)
        self.setObjectName('transport')
        self.setAccessibleName('全曲播放位置')
        self.setToolTip('点击或拖动调整播放位置，左右键移动一秒')
        self.setMinimumWidth(72)
        self.setFixedHeight(28)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setSingleStep(1000)
        self.setPageStep(5000)
        self.setRange(0,0)
        self.dragging=False

    def event(self,event):
        # A mouse release may go to another window after Alt+Tab or a popup.
        if getattr(self,'dragging',False) and event.type() in (
                QEvent.UngrabMouse,QEvent.WindowDeactivate,QEvent.Hide,QEvent.FocusOut):
            self.abandoned.emit()
        return super().event(event)

    def paintEvent(self,event):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w=self.width()-14
        y=self.height()/2
        x=7+w*self.value()/max(1,self.maximum())
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(colors['border']))
        p.drawRoundedRect(QRectF(7,y-2,w,4),2,2)
        p.setBrush(QColor(colors['accent'] if self.isEnabled() else colors['disabled']))
        p.drawRoundedRect(QRectF(7,y-2,x-7,4),2,2)
        radius=6.4 if self.dragging or self.hasFocus() or self.underMouse() else 5.
        p.drawEllipse(QPointF(x,y),radius,radius)
        p.end()

    def move_to(self,event):
        self.setValue(round((event.position().x()-7)*self.maximum()/max(1,self.width()-14)))
        self.scrub.emit(self.value())
        event.accept()

    def mousePressEvent(self,event):
        if event.button()==Qt.LeftButton:
            self.dragging=True
            self.start.emit()
            self.move_to(event)
        else:super().mousePressEvent(event)
    def mouseMoveEvent(self,event):
        if self.dragging:self.move_to(event)
    def mouseReleaseEvent(self,event):
        if self.dragging and event.button()==Qt.LeftButton:
            self.dragging=False
            self.move_to(event)
            self.finish.emit(self.value())
            self.update()
    def keyPressEvent(self,event):
        old=self.value()
        super().keyPressEvent(event)
        if old!=self.value():self.finish.emit(self.value())
    def wheelEvent(self,event):
        event.ignore()


class Transport(QWidget):
    failed=Signal(str)
    output_notice=Signal(object,str)
    voice_failed=Signal(object,str)
    preferences_changed=Signal()
    def __init__(self,win):
        super().__init__()
        self.win=win
        self.options=preferences(win.prefs)
        self.library=Library(win.data)
        self.source,self.preset=self.library.restore(win.prefs.get('piano_voice'))
        previous=win.prefs.get('soundfont_presets',{})
        self.last_presets=previous if isinstance(previous,dict) else {}
        self.player=Player(self.failed.emit,voice=self.voice,on_fallback=self.voice_failed.emit,
                           on_notice=self.output_notice.emit)
        self.output_notice.connect(self.show_output_notice,Qt.QueuedConnection)
        self.failed.connect(self.audio_error,Qt.QueuedConnection)
        self.voice_failed.connect(self.fallback,Qt.QueuedConnection)
        self.line=self.run=self.page=self.identity=None
        # Keep only seconds per work in this window. The detail widget is
        # reused and can already point to the next score when we detach.
        self.saved_positions={}
        self.saved_versions={}
        self.document=None
        self.position=0.
        self.positioned=False
        self.following=False
        self.browsing=False
        self.rate=1.
        self.was_playing=False
        self.last_marker=None
        self.error=''
        self.timer=QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(25)
        self.timer.timeout.connect(self.tick)
        self.follow_drag=QTimer(self)
        self.follow_drag.setSingleShot(True)
        self.follow_drag.timeout.connect(lambda:self.cursor(paused=True))
        self.defer=QTimer(self)
        self.defer.setSingleShot(True)
        self.defer.timeout.connect(win.save)
        self.prime=QTimer(self)
        self.prime.setSingleShot(True)
        self.prime.timeout.connect(self.prepare_audio)
        self.rewind=tool('rewind','回到开头    Home',self.beginning)
        self.play=tool('play','播放    Space',self.toggle)
        self.play.setCheckable(True)
        self.play.installEventFilter(self)
        self.time=button('00:00 / 00:00',self.jump_menu,'tool')
        self.time.setAccessibleName('播放时间，点击定位')
        self.time.setToolTip('跳转到指定时间或小节')
        self.time.setFixedWidth(118)
        self.place=button('1.1',self.jump_menu,'tool')
        self.place.setAccessibleName('播放位置，小节与拍')
        self.place.setFixedWidth(66)
        self.track=Seekbar()
        self.track.start.connect(self.start_drag)
        self.track.scrub.connect(self.scrub)
        self.track.finish.connect(self.finish_drag)
        self.track.abandoned.connect(self.cancel_drag)
        self.speed=button('100%',self.tempo_menu,'tool')
        self.speed.setFixedWidth(66)
        self.speed.setToolTip('调整播放速度，保持原调')
        self.keyboard_toggle=tool('piano','钢琴键盘    P',self.toggle_keys,check=True)
        bar=box(QHBoxLayout,self,0,3)
        for w in (self.rewind,self.play,self.time,self.track,self.place,self.speed,self.keyboard_toggle):
            if w is not self.track:w.setFixedHeight(30)
            bar.addWidget(w,1 if w is self.track else 0)
        self.setMaximumWidth(804)
        self.shortcuts={}
        for seq,slot in [('Space',self.toggle),('P',self.keyboard_toggle.click),('Home',self.beginning)]:
            sc=QShortcut(QKeySequence(seq),win,activated=slot)
            sc.setAutoRepeat(False)
            sc.setEnabled(False)
            self.shortcuts[seq]=sc
        self.hide()

    def eventFilter(self,obj,event):
        if obj is self.play and event.type()==QEvent.Enter:
            self.prepare_audio()
        return super().eventFilter(obj,event)

    def prepare_audio(self):
        if self.page and self.line and self.isVisible() and not self.run:
            self.prime.stop()
            self.player.prepare()

    @property
    def voice(self):
        return self.source.choose(self.preset)

    def last_preset(self,source):
        if source.digest==self.source.digest:return self.preset
        pair=self.last_presets.get(source.digest)
        if isinstance(pair,list) and len(pair)==2 and all(type(n) is int for n in pair):
            return source.find(*pair)

    def forget_sound(self,source):
        self.last_presets.pop(source.digest,None)
        if source.digest!=self.source.digest:self.win.save()

    def use_sound(self,source,preset,prepared=None):
        if prepared is not None:self.player.adopt(prepared)
        self.source,self.preset=source,preset
        self.last_presets[source.digest]=[preset.bank,preset.program]
        self.win.prefs['soundfont_presets']=self.last_presets
        self.win.prefs['piano_voice']=self.voice.settings()
        self.preferences_changed.emit()
        self.win.save()

    def fallback(self,voice,message):
        if voice!=self.voice:return
        self.use_sound(BASIC,BASIC.presets[0])
        self.win.statusBar().showMessage('已切回内置三角钢琴。'+message[:100],9500)

    def open_sounds(self,paths=()):
        from .sounds import SoundDialog
        resume=self.run is not None
        identity=self.identity
        self.pause(follow=False)
        self.player.stop()
        dialog=SoundDialog(self)
        try:
            if paths:QTimer.singleShot(0,lambda:dialog.import_files(paths))
            dialog.exec()
        finally:
            dialog.deleteLater()
        if resume and self.page and self.identity==identity and self.line:
            self.start()

    def option(self,key,value,*,save_later=False):
        self.options[key]=value
        self.commit_options(save_later)

    def commit_options(self,save_later=False):
        self.win.prefs['piano']=self.options.copy()
        self.preferences_changed.emit()
        if save_later:self.defer.start(400)
        else:
            self.defer.stop()
            self.win.save()

    def reset_options(self):
        self.options.update(DEFAULTS)
        self.commit_options()

    def toggle_keys(self):
        if not self.page:return
        visible=self.keyboard_toggle.isChecked()
        self.page.piano.setVisible(visible)
        self.option('visible',visible)
        if not visible and hasattr(self.page,'chord') and self.page.chord.isChecked():
            self.page.chord.click()
        self.win.menus.keys.setChecked(visible)

    def follow_button(self):
        control=button('回到播放位置',self.resume_follow,'follow','focus',
                       '恢复自动跟谱，保持当前播放进度')
        control.setFixedHeight(28)
        control.hide()
        return control

    def set_browsing(self,value):
        # Browsing changes the viewport only. The clock, seekbar and keyboard
        # continue to use the same audio run, including while the page renders.
        if self.browsing==value:return
        self.browsing=value
        self.last_marker=None
        self.page.follow_button.setVisible(value)

    def browse(self,page):
        if self.page is page and self.run is not None:
            self.set_browsing(True)

    def resume_follow(self):
        if not self.browsing:return
        self.set_browsing(False)
        if self.run:self.tick()
        else:self.cursor(paused=True)

    def forget_position(self,folder):
        self.saved_positions.pop(folder,None)
        self.saved_positions.pop(folder/'scorevideo',None)
        self.saved_versions.pop(folder,None)

    def attach(self,page,*,refresh=False):
        edit=page is not None and hasattr(page,'model')
        identity=(getattr(page,'work_folder',page.folder),page.model if edit else page.stem) if page else None
        self.setVisible(page is not None)
        self.win.menus.keys.setVisible(page is not None)
        self.win.menus.piano_settings.setVisible(page is not None)
        self.win.menus.piano_separator.setVisible(page is not None)
        if not refresh and self.page is page and self.identity==identity:return
        same=bool(page and self.page and self.identity[0]==identity[0])
        if not same or self.page is not page:self.set_browsing(False)
        carry=self.run if same else None
        if carry:
            self.timer.stop()
            self.position=carry.position()
        else:
            self.pause(follow=False)
            self.player.stop()
        if not same and self.identity and self.line and self.positioned:
            folder=self.identity[0]
            if self.position>0:self.saved_positions[folder]=self.position
            else:self.saved_positions.pop(folder,None)
            if self.document:
                project,stem=self.document
                if self.position>0:self.saved_versions[project]=str(stem)
                else:self.saved_versions.pop(project,None)
        if page is None:self.document=None
        elif not edit:self.document=(page.folder,page.stem)
        if self.page is not None:
            self.page.cursor_at(None)
            self.page.piano.keys.playing(None)
        self.page=page
        self.prime.stop()
        self.identity=identity
        self.line=self.last_marker=None
        self.cancel_drag()
        self.error=''
        for sc in self.shortcuts.values():sc.setEnabled(page is not None)
        if not page:return
        if not same:
            self.position=self.saved_positions.get(identity[0],0.)
            self.positioned=self.position>0.
        visible=self.options.get('visible',edit)
        self.keyboard_toggle.setChecked(visible)
        self.win.menus.keys.setChecked(visible)
        page.piano.setVisible(visible)
        self.rebuild()
        # Don't load audio in the library, during rapid navigation, or when
        # an analysis is already busy. Hover and explicit play can start sooner.
        if self.line and not carry and self.win.jobs.active<0:
            self.prime.start(700)
        if carry:
            # With matching music there is no reason to interrupt a sustained
            # chord just because the visible representation of the score changed.
            self.position=min(carry.position(),self.line.duration) if self.line else 0.
            if not self.line or self.position>=self.line.duration:
                self.player.stop()
                self.run=None
                self.update_buttons()
                self.update_time()
            elif self.line.times!=carry.line.times or self.line.frames!=carry.line.frames:
                self.run=self.player.play(self.line,self.position,self.rate)
            if self.run:
                self.timer.start()
                self.tick()
        elif self.positioned:self.cursor(paused=True)

    def rebuild(self):
        import xml.etree.ElementTree as ET
        self.last_marker=None
        try:
            self.line=Timeline(self.page.model) if hasattr(self.page,'model') else (
                Timeline.printed(self.page.stem.with_suffix('.musicxml')))
            self.error=''
        except (ValueError,IndexError,KeyError,OSError,TypeError,OverflowError,ET.ParseError) as ex:
            self.line=None
            self.set_browsing(False)
            self.error='这个版本无法按谱播放。'+str(ex)[:112]
        for w in (self.rewind,self.play,self.place,self.speed,self.time,self.track):
            w.setEnabled(self.line is not None)
        self.track.setMaximum(round(1000*self.line.duration) if self.line else 0)
        self.position=min(self.position,self.line.duration) if self.line else 0.
        self.update_buttons()
        self.update_time()

    def update_buttons(self):
        active=self.run is not None
        self.play.setChecked(active)
        if self.page and hasattr(self.page,'chord_mode'):self.page.chord_mode()
        set_symbol(self.play,'pause' if active else 'play')
        tip=self.error or (('暂停' if active else '播放')+'    Space')
        self.play.setAccessibleName(tip)
        self.play.setToolTip(tip)

    def update_time(self):
        pos=self.position
        total=self.line.duration if self.line else 0.
        label=time_text(pos)+' / '+time_text(total)
        if self.time.text()!=label:self.time.setText(label)
        if not self.track.dragging:self.track.setValue(round(pos*1000))
        if self.line:
            bar,beat=self.line.location(pos)
            at=f'{bar+1}.{beat}'
            if self.place.text()!=at or not self.place.toolTip():
                self.place.setText(at)
                self.place.setToolTip(f'第 {bar+1} 小节，第 {beat} 拍。点击定位。')
        else:self.place.setText('—')

    def show_output_notice(self,run,message):
        if self.player.request is run:self.win.statusBar().showMessage(message,8500)

    def audio_error(self,msg):
        # A queued failure can arrive after the user has already started
        # another run. Never stop that healthy run for its predecessor.
        if self.run is not None and self.run.error!=msg:return
        self.pause()
        self.win.statusBar().showMessage('钢琴播放失败。'+msg[:135],6500)

    def toggle(self):
        if self.run:self.pause()
        else:self.start()

    def start(self):
        if not self.page:return
        if self.track.dragging:self.cancel_drag()
        if hasattr(self.page,'model') and self.line and self.line.generation!=self.page.model.generation:
            self.rebuild()
        if self.line is None:
            self.win.statusBar().showMessage(self.error,5000)
            return
        if self.position>=self.line.duration-.001:
            self.set_browsing(False)
            self.position=0.
        self.positioned=True
        self.prime.stop()
        self.run=self.player.play(self.line,self.position,self.rate)
        self.update_buttons()
        self.timer.start()
        self.tick()

    def pause(self,follow=True):
        self.timer.stop()
        if not self.run:return
        self.position=self.run.position()
        self.player.pause()
        self.run=None
        self.update_time()
        self.update_buttons()
        if follow:self.cursor(paused=True)

    def tick(self):
        if self.run is None:return
        self.position=self.run.position()
        self.update_time()
        self.cursor()
        if self.position>=self.line.duration:
            self.run=None
            self.timer.stop()
            self.update_buttons()
            self.cursor(paused=True)

    def cursor(self,paused=False):
        if not self.line or not self.page:return
        now=self.position
        cue=self.line.cue(now)
        index=self.line.frame_index(now)
        if self.run:
            frame=self.run.frame(index)
        else:
            frame=self.line.entry_frames(now).get(index,self.line.frames[index])
        self.page.piano.keys.playing(frame.active)
        bar=self.line.cursor_bar(now)
        marker=(bar,cue,paused)
        if marker!=self.last_marker:
            self.last_marker=marker
            # Following the cursor may select a row. That selection must not
            # snap a precise seek or pause back to the beginning of the note.
            self.following=True
            try:self.page.cursor_at(cue,bar,paused=paused)
            finally:self.following=False

    def beginning(self):
        self.seek(0.)

    def seek(self,pos,follow=True,*,keep_view=False):
        if not self.line:return
        if self.track.dragging:self.cancel_drag()
        if not keep_view:self.set_browsing(False)
        self.positioned=True
        active=self.run is not None
        self.position=max(0.,min(self.line.duration,pos))
        if active and self.position>=self.line.duration:
            self.player.pause()
            self.run=None
            self.timer.stop()
            self.update_buttons()
        elif active:
            self.run=self.player.play(self.line,self.position,self.rate)
        self.update_time()
        if follow or active:self.cursor(paused=not self.run)

    def start_drag(self):
        self.set_browsing(False)
        self.was_playing=bool(self.run)
        # The old page is about to be replaced. Avoid synchronously indexing
        # the previous cursor location while audio is stopped.
        self.pause(follow=False)

    def cancel_drag(self):
        self.follow_drag.stop()
        self.was_playing=False
        self.track.dragging=False
        self.track.update()

    def scrub(self,value):
        self.positioned=True
        self.position=value/1000.
        self.update_time()
        if not self.follow_drag.isActive():self.follow_drag.start(60)

    def finish_drag(self,value):
        self.follow_drag.stop()
        if not self.line:return
        resume=self.was_playing and value/1000.<self.line.duration-.001
        self.was_playing=False
        # Start the audio worker before following a potentially expensive PDF
        # page. start() already draws the new position on its first tick.
        self.seek(value/1000.,follow=not resume)
        if resume:self.start()

    def point(self,uid,*,listen=True):
        if not self.line or uid not in self.line.starts:return
        self.last_marker=None
        self.page.piano.keys.playing(None)
        self.page.cursor_at(None)
        self.seek(self.line.sounding_start(uid),follow=False)
        if listen and not self.run:self.preview_note(uid)

    def preview_note(self,uid):
        if not self.line or not self.options['preview']:return
        key=self.line.pitches.get(uid)
        if key is None or uid not in self.line.velocities:return
        pattern=self.line.ornament_preview(uid,self.options['duration']/1000,
                                           self.options['whole_chord'],self.options['dynamics'])
        if pattern is not None:
            self.player.preview_sequence(pattern)
            return
        levels=self.line.chords[uid] if self.options['whole_chord'] else {key:self.line.velocities[uid]}
        self.player.preview(levels,self.options['duration']/1000,levels if self.options['dynamics'] else 82)

    def edited(self,page,uid,*,listen=False):
        if page is not self.page:return
        self.pause(follow=False)
        self.rebuild()
        self.point(uid,listen=listen)

    def set_rate(self,rate):
        self.rate=rate
        self.speed.setText(f'{rate:.0%}')
        if self.run:self.player.retime(self.run,rate)

    def tempo_menu(self):
        menu=QMenu(self)
        for percent in (25,50,65,75,85,100,110,125,150,175,200):
            action=menu.addAction(str(percent)+'%'+('   原速' if percent==100 else ''))
            action.setCheckable(True)
            action.setChecked(percent==round(100*self.rate))
            action.triggered.connect(lambda checked=False,p=percent:self.set_rate(p/100))
        menu.exec(self.speed.mapToGlobal(self.speed.rect().bottomLeft()))
        menu.deleteLater()

    def jump_menu(self):
        if not self.line:return
        menu=QMenu(self)
        panel=QWidget()
        layout=box(QVBoxLayout,panel,(12,8,12,8),8)
        seconds=QTimeEdit()
        start=QTime(0,0)
        seconds.setDisplayFormat('HH:mm:ss.zzz' if self.line.duration>=3600 else 'mm:ss.zzz')
        seconds.setTimeRange(start,start.addMSecs(min(86399999,round(self.line.duration*1000))))
        seconds.setTime(start.addMSecs(round(self.position*1000)))
        number=QSpinBox()
        number.setRange(1,len(self.line.bars))
        number.setValue(self.line.cursor_bar(self.position)+1)
        def go(time):
            menu.close()
            self.seek(time)
        for title,field,jump in [('时间',seconds,lambda:go(start.msecsTo(seconds.time())/1000)),
                                 ('小节',number,lambda:go(self.line.bar_entry(number.value()-1)))]:
            field.setAccessibleName('跳转'+title)
            field.setMinimumSize(128,32)
            field.lineEdit().returnPressed.connect(jump)
            layout.addLayout(row(label(title,13),field,button('跳转',jump,'plain'),gap=6))
        action=QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        owner=self.sender() or self.time
        menu.exec(owner.mapToGlobal(owner.rect().bottomLeft()))
        menu.deleteLater()
