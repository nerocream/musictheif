"""Clickable tempo and signature overview, with bar-level evidence and MIDI copies."""
import xml.etree.ElementTree as ET
from PySide6.QtCore import QPointF,QRectF
from PySide6.QtGui import QPainter,QPainterPath,QPen,QLinearGradient
from PySide6.QtWidgets import QTableWidget,QTableWidgetItem,QAbstractItemView,QHeaderView,QToolTip

from .common import *


def key_text(key):
    k=key['fifths']
    sig='无升降号' if k==0 else str(abs(k))+(' 个升号' if k>0 else ' 个降号')
    if not key.get('mode'):return sig
    name=key['name'].rstrip('m').replace('b','♭').replace('#','♯')
    return name+(' 小调' if key['mode']=='minor' else ' 大调')


class TempoGraph(QWidget):
    chosen=Signal(int)
    def __init__(self,bars,keys):
        super().__init__()
        self.bars=bars
        self.keys=keys
        self.index=0
        self.setAccessibleName('每小节平均速度，可左右移动选择小节')
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(92)
        self.setMaximumHeight(134)
        bpm=[b['bpm'] for b in bars]
        low,high=min(bpm),max(bpm)
        self.low=max(0,int(low)-1)
        self.high=max(self.low+3,int(high)+2)

    def point(self,i):
        x=50+max(1,self.width()-70)*i/max(1,len(self.bars)-1)
        y=12+(self.height()-39)*(self.high-self.bars[i]['bpm'])/(self.high-self.low)
        return QPointF(x,y)

    def value_at(self,x):
        return min(len(self.bars)-1,max(0,round((x-50)*(len(self.bars)-1)/max(self.width()-70,1))))

    def mouseMoveEvent(self,e):
        i=self.value_at(e.position().x())
        if e.buttons()&Qt.LeftButton:
            self.chosen.emit(i)
        b=self.bars[i]
        QToolTip.showText(e.globalPosition().toPoint(),f"第 {b['bar']} 小节   {b['bpm']:.1f} BPM   {b['meter']}",self)

    def mousePressEvent(self,e):
        if e.button()==Qt.LeftButton:self.chosen.emit(self.value_at(e.position().x()))

    def keyPressEvent(self,e):
        if e.key() in (Qt.Key_Left,Qt.Key_Right):
            self.chosen.emit(max(0,min(len(self.bars)-1,self.index+(1 if e.key()==Qt.Key_Right else -1))))
        else:super().keyPressEvent(e)

    def paintEvent(self,e):
        p=QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        font=self.font()
        font.setPixelSize(12)
        p.setFont(font)
        border=QColor(colors['line'])
        ink=QColor(colors['sub'])
        accent=QColor(colors['accent'])
        h=self.height()-27
        for j in range(3):
            y=12+j*(h-12)/2
            val=self.high-j*(self.high-self.low)/2
            p.setPen(ink)
            p.drawText(QRectF(0,y-10,40,20),Qt.AlignRight|Qt.AlignVCenter,str(round(val)))
            p.setPen(border)
            p.drawLine(QPointF(50,y),QPointF(self.width()-20,y))
        path=QPainterPath()
        path.moveTo(self.point(0))
        for i in range(1,len(self.bars)):path.lineTo(self.point(i))
        area=QPainterPath(path)
        area.lineTo(self.point(len(self.bars)-1).x(),h)
        area.lineTo(50,h)
        area.closeSubpath()
        fill=QLinearGradient(0,0,0,h)
        tint=QColor(accent)
        tint.setAlpha(57)
        fill.setColorAt(0,tint)
        tint.setAlpha(4)
        fill.setColorAt(1,tint)
        p.fillPath(area,fill)
        p.setPen(QPen(accent,2.1))
        p.drawPath(path)
        for k in self.keys[1:]:
            x=self.point(k).x()
            p.setPen(QPen(ink,1,Qt.DashLine))
            p.drawLine(QPointF(x,10),QPointF(x,h))
        p.setPen(ink)
        for i in sorted({round(j*(len(self.bars)-1)/5) for j in range(6)}):
            p.drawText(QRectF(self.point(i).x()-21,h+4,42,19),Qt.AlignCenter,str(self.bars[i]['bar']))
        selected=self.point(self.index)
        p.setPen(QPen(accent,1.35))
        p.drawLine(QPointF(selected.x(),9),QPointF(selected.x(),h+1))
        p.setBrush(accent)
        p.setPen(QPen(QColor(colors['field']),2))
        p.drawEllipse(selected,5,5)
        p.end()


def _lead_in(rows):
    """An anticipated chord belongs to the printed measure being auditioned."""
    lead=min((r[0] for r in rows),default=0.)
    if lead>=0:return rows
    return [(t-lead,length,key,value) for t,length,key,value in rows]


def _notes(plan,events,index,played,glissandi=None,grace_bars=None):
    b=plan['bars'][index]
    out=[]
    by_uid={n.get('xml_index'):n for n in events} if glissandi else {}
    for n in events:
        if n.get('bar')!=b['bar']:
            # DuET omits the bar and quarter for zero-duration notes. Only
            # reclaim them when the playback matcher verified the entire run.
            if not played or not grace_bars or grace_bars.get(n.get('input_id'))!=index:
                continue
        if played:
            a,z=n['onset_s'],n['pedal_end_s']
        else:
            approx=b['start_s']+60*(n['q']-b['q'])/b['bpm']
            a,z=n.get('written_start_s',approx),n['written_end_s']
        run=(glissandi or {}).get(n.get('xml_index'))
        if run and (not played or run[1]) and run[0] in by_uid:
            stop=by_uid[run[0]]
            endpoint=(stop['onset_s'] if played else
                      stop.get('written_start_s',b['start_s']+60*(stop['q']-b['q'])/b['bpm']))
            span=endpoint-a
            if span>0:
                for (u,k,v),(end,_,_) in zip(run[2],run[2][1:]):
                    out.append((a-b['start_s']+span*u,span*(end-u),k,v))
                continue
        out.append((a-b['start_s'],max(.045,min(4.,z-a)),n['midi'],n.get('velocity',76)))
    return _lead_in(out)


def _gesture_bars(line,bars):
    """Share attacks with the player only in measures with realized gestures."""
    if not (line.ornaments or line.rapid or line.glissandi or line.rolls or line.graces) or len(line.bars)!=len(bars):
        return {}
    if any(str(b.get('bar',number))!=number for b,number in zip(bars,line.numbers)):
        return {}
    affected={line.bar_at(t) for t,_,_,_ in line.rapid.values()}
    owner={}
    for group in (line.graces,line.rolls):
        for uid,(at,_,key,_) in group.items():
            original=line.bar_at(line.starts[uid])
            owner[at,key]=original
            affected.update((line.bar_at(at),original))
    affected.update(line.bar_at(t) for rows in line.ornaments.values() for t,_,_,_ in rows)
    for uid,(stop,_,_) in line.glissandi.items():
        affected.update(range(line.bar_at(line.starts[uid]),line.bar_at(line.starts[stop])+1))
    result={i:[] for i in affected}
    down={}
    for t,frame in zip(line.times,line.frames):
        for key in list(down):
            if key in frame.active and key not in frame.attacks:continue
            a,velocity=down.pop(key)
            i=owner.get((a,key),line.bar_at(a))
            if i in result:
                result[i].append((a-line.bars[i],t-a,key,velocity))
        for key in frame.attacks:down[key]=(t,frame.active[key])
    return {i:_lead_in(rows) for i,rows in result.items()}


def _playback(path,bars):
    """Group the actual written MIDI by measure. Preserve ties and tempo changes."""
    from bisect import bisect_right
    from collections import defaultdict,deque
    import mido
    xml=path.with_suffix('.musicxml')
    gestures={}
    if xml.is_file():
        from pianoplayer import Timeline
        try:
            gestures=_gesture_bars(Timeline.printed(xml),bars)
        except (ET.ParseError,ValueError,TypeError,KeyError,IndexError,OSError):
            pass
    mid=mido.MidiFile(path)
    edges=[round(b['q']*mid.ticks_per_beat) for b in bars]
    pending=defaultdict(deque)
    result=[[] for b in bars]
    tempo=500000
    t=0.
    tick=0
    for msg in mido.merge_tracks(mid.tracks):
        tick+=msg.time
        t+=mido.tick2second(msg.time,mid.ticks_per_beat,tempo)
        if msg.type=='set_tempo':
            tempo=msg.tempo
        if msg.type not in ('note_on','note_off'):continue
        keys=pending[msg.channel,msg.note]
        if msg.type=='note_on' and msg.velocity>0:
            keys.append((max(0,bisect_right(edges,tick)-1),t,msg.velocity))
        elif keys:
            i,a,v=keys.popleft()
            result[i].append((max(0.,a+bars[0]['start_s']-bars[i]['start_s']),
                              max(.045,min(4.,t-a)),msg.note,v))
    for i,rows in gestures.items():
        result[i]=rows
    return result


class MusicReview(QDialog):
    def __init__(self,parent,folder,plan):
        super().__init__(parent)
        self.setWindowTitle('速度、调性与识别复核')
        self.resize(880,665)
        self.setMinimumSize(735,535)
        self.folder,self.plan=Path(folder),plan
        self.audio=load_json(self.folder/'analysis/articulation.json',[])
        self.glissandi=None
        self.grace_bars={}
        self.written={}
        self.bars=plan['bars']
        self.feedback=getattr(parent,'feedback_info',{}) or {}
        self.variants={}
        self.changes=[]
        for action in self.feedback.get('accepted',[]):
            kind=action['kind']
            if kind=='dynamics':
                title='小节力度调整 '+f"{(action['gain']-1)*100:+.1f}%"
            elif kind=='release':
                from fingering.review import pitch_name
                title=f"{pitch_name(action['pitch'])} 提前松键 {action['advance_ms']} 毫秒"
            else:
                from fingering.review import pitch_name
                title=('补入 ' if kind=='add' else '移除 ')+pitch_name(action['pitch'])
            self.changes.append(dict(bar=action['bar'],category='回放优化',title=title,
                                detail='原音轨与实际回放交叉核验通过。可试听原谱和优化版，工作稿单独保留。',
                                xml_index=action.get('uid',(action.get('uids') or [None])[0])))
        self.by_number={b['bar']:i for i,b in enumerate(self.bars)}
        self.changes.sort(key=lambda r:self.by_number.get(r['bar'],0))
        self.keys=plan['keys']
        self.key_starts=[self.by_number[key['bar']] for key in self.keys]
        self.index=0
        self.selection=set()
        self.target=None
        self.new_midi=None
        self.exporting=False
        self.playing=False
        self.player=parent.win.transport.player
        self.preview_timer=QTimer(self)
        self.preview_timer.setInterval(35)
        self.preview_timer.timeout.connect(self.preview_tick)
        self.uid=None
        self.related=None
        root=box(QVBoxLayout,self,(20,17,20,16),12)
        self.header_text=label('演奏与谱面',21,INK,True)
        self.section=combo([(f"第 {k['bar']}–{k['end']} 小节    "+key_text(k),i) for i,k in enumerate(self.keys)])
        self.section.setAccessibleName('跳到调性段')
        self.section.setMinimumWidth(206)
        self.section.setToolTip('依据持续出现的音符和低音推断调性，可在谱面核对。')
        root.addLayout(row(self.header_text,None,label('调性段',13,MUTED),self.section))
        top,body=card((14,11,14,10),5)
        self.bar_label=label('',15,INK,True)
        self.position=label('',13,MUTED)
        self.bpm=label('',15,PRIMARY,True)
        body.addLayout(row(self.bar_label,self.position,None,self.bpm))
        self.graph=TempoGraph(self.bars,self.key_starts)
        body.addWidget(self.graph)
        self.graph.chosen.connect(self.locate)
        self.section.activated.connect(lambda i:self.locate(self.key_starts[i]))
        self.hear_performance=button('听演奏 MIDI',lambda:self.play(True),'plain','play')
        self.hear_score=button('听谱面',lambda:self.play(False),'plain','play')
        self.hear_performance.setToolTip('用本地合成音色试听本小节，包含原始起音与踏板延长。')
        self.hear_score.setToolTip('按制谱时值合成试听，使用局部速度。')
        self.jump=button('定位到谱面',self.open_bar,'primary','pen')
        self.hear_better=button('听优化版',lambda:self.play(False,True),'plain','play')
        self.hear_better.setVisible(bool(self.changes))
        self.hear_better.setToolTip('按优化版 MIDI 试听。各版本使用同一种本地合成音色。')
        if self.changes:self.hear_score.setText('  听原谱')
        body.addLayout(row(label('每小节平均速度',12,MUTED),None,self.hear_performance,self.hear_score,self.hear_better,self.jump,gap=6))
        root.addWidget(top)
        middle,content=card((14,11,14,12),8)
        issues=plan['issues']
        priority=[('优先复核','priority')] if any(i.get('priority',0)>1 for i in issues) else []
        variants=[('回放优化','feedback')] if self.changes else []
        current=getattr(parent,'stem',None)
        if self.changes and current==getattr(parent,'feedback_stem',None):
            priority=variants+priority
            variants=[]
        self.filter=combo(priority+variants+[('全部类别','')]+[(name,name) for name in dict.fromkeys(r['category'] for r in issues)])
        self.filter.setAccessibleName('筛选疑点')
        self.filter.currentIndexChanged.connect(self.populate)
        self.total=label('',15,INK,True)
        self.paired=button('对照乐句',self.compare_bar,'plain')
        self.paired.hide()
        self.info=ElidedLabel(12,False)
        self.info.setProperty('tone',MUTED)
        p=plan['summary']['playback']
        self.info.setText(f"回放含 {p['tempo_events']} 个速度点  ·  {p['cc64']} 条踏板事件")
        content.addLayout(row(self.total,(self.info,1),self.paired,self.filter))
        self.table=QTableWidget(0,4)
        self.table.setHorizontalHeaderLabels(['小节','类别','核对内容','修正 MIDI'])
        self.table.setAccessibleName('识别疑点')
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(33)
        self.table.setShowGrid(False)
        self.table.horizontalHeader().setSectionResizeMode(2,QHeaderView.Stretch)
        for j,w in [(0,70),(1,75),(3,134)]:self.table.setColumnWidth(j,w)
        self.table.setMinimumHeight(82)
        self.table.currentCellChanged.connect(self.choose)
        self.table.cellDoubleClicked.connect(lambda r,c:self.open_bar() if c!=3 else None)
        self.table.itemChanged.connect(self.toggle)
        content.addWidget(self.table,1)
        self.hint=label('',13,MUTED,wrap=True)
        self.hint.setMinimumHeight(32)
        content.addWidget(self.hint)
        root.addWidget(middle,1)
        self.notice=ElidedLabel(13,False)
        self.notice.setProperty('tone',MUTED)
        self.notice.setText('疑点仅供核对，原始演奏与乐谱保持不变。')
        self.export=button('另存修正 MIDI',self.save,'','save')
        self.export.setToolTip('仅调整勾选的音符，副本保存在当前曲目的 assisted 目录。')
        self.export.setEnabled(False)
        self.export.setVisible(any(r.get('edit') for r in issues))
        self.rebuild=button('用副本制谱',self.import_copy,'primary')
        self.rebuild.hide()
        self.done_button=button('关闭',self.reject)
        root.addLayout(row((self.notice,1),self.export,self.rebuild,self.done_button))
        self.populate()
        if not self.rows:self.locate(0)

    def populate(self,*args):
        category=self.filter.currentData()
        self.rows=self.changes if category=='feedback' else [r for r in self.plan['issues'] if not category or category==r['category'] or
                   (category=='priority' and r.get('priority',0)>1)]
        self.total.setText(f"待核对  {len(self.rows)} / {len(self.plan['issues'])}" if category else
                           f'待核对  {len(self.rows)}')
        self.table.setColumnHidden(3,category=='feedback')
        self.export.setVisible(category!='feedback' and any(r.get('edit') for r in self.plan['issues']))
        if category=='feedback':
            self.total.setText(f'回放优化  {len(self.changes)} 处')
            self.info.setText(f"综合误差下降 {self.feedback['improvement_pct']:g}%  ·  {len(self.feedback['trials'])} 轮核验")
        else:
            p=self.plan['summary']['playback']
            self.info.setText(f"回放含 {p['tempo_events']} 个速度点  ·  {p['cc64']} 条踏板事件")
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.rows))
        for i,r in enumerate(self.rows):
            edit=r.get('edit')
            text=r['title']
            if r.get('priority')==3 and edit and (r.get('original_review') or r.get('video_s') is not None):
                text+='   ·   '+('画面未见击键' if (edit or {}).get('kind')=='audio_only' else '音画交叉验证')
            if r.get('cloud'):text+='   ·   '+r['cloud']
            action={'audio_only':'删音','early_release':'提前松键','visual_only':'补音'}.get((edit or {}).get('kind'),'')
            for col,value in enumerate((r.get('bars',r['bar']),r['category'],text,action)):
                w=QTableWidgetItem(value)
                if col<2:w.setTextAlignment(Qt.AlignCenter)
                if col==3 and edit:
                    w.setFlags(w.flags()|Qt.ItemIsUserCheckable)
                    w.setCheckState(Qt.Checked if str(r['id']) in self.selection else Qt.Unchecked)
                if col==1 and r.get('priority',0)>1:w.setForeground(QColor(colors['accent']))
                w.setToolTip(r['detail'])
                self.table.setItem(i,col,w)
        self.table.blockSignals(False)
        self.table.setVisible(bool(self.rows))
        if self.rows:
            self.table.setCurrentCell(0,2)
        else:
            self.hint.setText('没有需要特别核对的位置。可点选上方曲线，试听任意小节。')

    def toggle(self,w):
        if w.column()!=3 or w.row()<0:return
        value=str(self.rows[w.row()]['id'])
        if w.checkState()==Qt.Checked:self.selection.add(value)
        else:self.selection.discard(value)
        self.export.setEnabled(bool(self.selection))
        self.rebuild.hide()
        self.notice.setText(f'已选 {len(self.selection)} 处修正，只写入新 MIDI 副本。')

    def choose(self,index,*args):
        if not 0<=index<len(self.rows):return
        r=self.rows[index]
        self.locate(self.by_number[r['bar']],r)

    def locate(self,index,issue=None):
        self.index=index
        self.graph.index=index
        self.graph.update()
        b=self.bars[index]
        section=max(i for i,k in enumerate(self.key_starts) if k<=index)
        self.section.setCurrentIndex(section)
        self.bar_label.setText(f"第 {b['bar']} 小节")
        seconds=max(0,round(b['start_s']))
        self.position.setText(f"{b['meter']}   ·   {seconds//60:02d}:{seconds%60:02d}")
        suffix=b.get('label') or ''
        self.bpm.setText(f"{b['bpm']:.1f} BPM"+('   '+suffix if suffix and suffix!='bpm' else ''))
        self.uid=issue.get('xml_index') if issue else None
        self.related=(self.by_number.get(issue.get('related')) if issue else None)
        self.paired.setVisible(self.related is not None)
        if issue:
            self.hint.setText(issue['detail'])
        elif self.rows:
            self.table.clearSelection()
            self.table.setCurrentCell(-1,-1)
            self.hint.setText('可在上方试听所选小节，或定位到乐谱进行编辑。')

    def compare_bar(self):
        if self.related is not None:
            old=self.index
            self.locate(self.related)
            self.related=old
            self.paired.show()
            self.hint.setText('正在对照重复乐句。再次点击可返回原小节。')

    def play(self,played,better=False):
        from pianoplayer import NoteSequence
        button=self.hear_performance if played else self.hear_better if better else self.hear_score
        if self.playing:
            same=button is self.preview_button
            self.end_preview()
            if same:return
        if not played and self.changes:
            try:
                if better not in self.variants:
                    p=self.folder/('feedback/score.mid' if better else 'score.mid')
                    self.variants[better]=_playback(p,self.bars)
                notes=self.variants[better][self.index]
            except (OSError,EOFError,ValueError,IndexError,KeyError,TypeError,ET.ParseError) as exc:
                return warning(self,exc,'试听文件不可用')
        else:
            try:
                if self.glissandi is None:
                    path=self.folder/'score.musicxml'
                    if path.is_file():
                        from pianoplayer import Timeline
                        line=Timeline.printed(path)
                        self.glissandi=line.glissandi
                        self.grace_bars=line.grace_bars
                        self.written=_gesture_bars(line,self.bars)
                    else:self.glissandi={}
                notes=(self.written[self.index] if not played and self.index in self.written
                       else _notes(self.plan,self.audio,self.index,played,self.glissandi,self.grace_bars))
            except (OSError,ValueError,IndexError,KeyError,TypeError,ET.ParseError) as exc:
                return warning(self,exc,'试听文件不可用')
        try:
            sequence=NoteSequence.excerpt(notes)
        except (ValueError,TypeError,OverflowError) as exc:
            self.notice.setText(str(exc))
            return
        self.preview_run=self.player.play(sequence,0.)
        self.playing=True
        self.preview_button=button
        set_symbol(button,'stop')
        self.preview_timer.start()

    def preview_tick(self):
        run=self.preview_run
        if run.error or self.player.request is not run or run.position()>=run.line.duration:
            self.end_preview()
            if run.error:self.notice.setText(run.error)

    def end_preview(self):
        if not self.playing:return
        self.preview_timer.stop()
        if self.player.request is self.preview_run:self.player.stop()
        set_symbol(self.preview_button,'play')
        self.playing=False

    def done(self,result):
        self.end_preview()
        super().done(result)

    def open_bar(self):
        if self.exporting:return
        self.target=(self.index,self.uid)
        self.accept()

    def save(self):
        if self.exporting or not self.selection:return
        self.exporting=True
        self.export.setEnabled(False)
        self.table.setEnabled(False)
        self.rebuild.hide()
        self.notice.setText('正在校验演奏数据，另存修正副本…')
        selected=set(self.selection)
        folder=self.folder
        def write():
            from music.enhance import save_corrections
            return save_corrections(folder,selected)
        self.task=run_async(write,self.saved)

    def saved(self,path,error):
        self.exporting=False
        self.table.setEnabled(True)
        self.export.setEnabled(True)
        if error:
            self.notice.setText('无法另存修正副本。')
            warning(self,error)
            return
        self.new_midi=path
        self.notice.setText('已保存到 '+str(path))
        self.rebuild.show()

    def import_copy(self):
        if self.new_midi:
            self.target='midi'
            self.accept()

    def reject(self):
        if not self.exporting:super().reject()
