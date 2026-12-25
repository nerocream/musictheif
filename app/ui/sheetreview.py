"""Review a screen edition without applying its note IDs to another arrangement."""
import zipfile
from pathlib import Path
from PySide6.QtGui import QImage,QPixmap
from PySide6.QtWidgets import QCheckBox
from engine import fingerprint
from fingering.review import pitch_name
from .common import *
from .sheet import document,ScoreIndex,render_page
from .jobs import display_time


def edition(folder,meta):
    info=meta.get('scorevideo') or {}
    if not info.get('score'):return info,None
    stem=folder/'score' if meta.get('sheet_only') else folder/'scorevideo/score'
    try:
        if (all(stem.with_suffix(ext).is_file() for ext in ('.musicxml','.mscz','.pdf','.mid'))
                and fingerprint(stem.with_suffix('.musicxml'))==info['xml_sha256']
                and fingerprint(folder/'score.musicxml')==info['base_sha256']
                and fingerprint(folder/'scorevideo/result.json')==info['report_sha256']):
            return info,stem
    except (OSError,KeyError):pass
    return dict(status='fallback',reason='乐谱或画面核对记录已改变，已停用跨版本定位。'),None


def summary(info):
    if not info.get('score'):return info.get('reason','')
    data=info['score']
    stats=info['stats']
    parts=[f"检查 {stats['strips']} 行，读出 {data['bars']} 小节、{data['xml_notes']} 个音符。"]
    if info.get('source')=='pdf':
        parts[0]=f"原 PDF 共 {stats['pages']} 页、{stats['strips']} 行，读出 {data['xml_notes']} 个音符。"
        if stats.get('skipped_pages'):
            skipped='、'.join(str(p['page']) for p in stats['skipped_pages'][:12])
            parts.append(f"未读取第 {skipped} 页"+('等。' if len(stats['skipped_pages'])>12 else '。'))
        perf=info.get('performance') or {}
        if perf.get('status')=='matched':
            parts.append(f"匹配 {perf['matched']} / {perf['attacks']} 次起音，已校准力度。")
            if perf['pedals']:parts.append(f"同步 {perf['pedals']} 段踏板，打印时隐藏。")
            graces=(data.get('playback_check') or {}).get('grace_events')
            if graces:parts.append(f"已核对 {graces} 处短倚音的起音与松键。")
            if perf.get('ending'):parts.append(f"末尾和弦按演奏保留 {perf['ending']['held_s']:.2f} 秒。")
        elif perf.get('status')=='skipped':parts.append('演奏 MIDI 未能可靠配对，已保留 PDF 原谱。')
    elif info.get('primary'):parts.append('只有画面谱，回放按谱面时值。')
    if info.get('printed_bpm'):parts.append(f"谱面起始速度  ♩ = {info['printed_bpm']}")
    elif (info.get('performance') or {}).get('measured_bpm'):
        parts.append(f"未读到印刷速度，按演奏估计 ♩ = {info['performance']['measured_bpm']:.1f}。")
    elif not info.get('clock_source'):parts.append('未确认起始速度，默认按 ♩ = 120 试听。')
    if info.get('clock_source'):
        source='演奏' if info['clock_source']=='audio' else '音条'
        parts.append(f'本机按{source}变速回放，导出保留谱面速度。')
    if info['skipped']:parts.append(f"{info['skipped']} 行未读出，可能缺少小节。")
    if stats['unstable']:parts.append(f"{stats['unstable']} 个短暂画面未纳入。")
    if info['fingers']:parts.append(f"{info['fingers']} 处印刷指法候选，尚未校对。")
    for key,match in info['compared'].items():
        label='演奏' if key=='audio' else '音条'
        if match['status'] in ('partial','aligned'):
            parts.append(f"与{label}对齐 {match['bars']} 小节，匹配 {match['matched']} / {match['total']} 次起音。")
        else:parts.append(f'未与{label}可靠对齐，独立保留。')
    return '\n'.join(parts)


class Picture(QLabel):
    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Ignored,QSizePolicy.Expanding)
        self.setMinimumHeight(126)
        self.setStyleSheet('background: white; color: #556270; border-radius: 6px; padding: 4px')
        self.picture=None

    def display(self,picture):
        self.picture=picture
        if picture is None:self.setText('未能可靠定位，可打开整谱核对')
        else:self.refit()

    def refit(self):
        if self.picture:
            self.setPixmap(self.picture.scaled(max(1,self.width()-14),max(1,self.height()-14),
                                                Qt.KeepAspectRatio,Qt.SmoothTransformation))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.refit()


def _crop(folder,row,index,notes,number):
    if not row.get('preview'):return None
    with zipfile.ZipFile(folder/'scorevideo/evidence.zip') as archive:
        item=archive.getinfo(f'{index}.png')
        if item.file_size>2_000_000:return None
        data=archive.read(item)
    if (data[:8]!=b'\x89PNG\r\n\x1a\n' or int.from_bytes(data[16:20],'big')>1280
            or int.from_bytes(data[20:24],'big')>400):return None
    image=QImage.fromData(data,'PNG')
    if image.isNull():return None
    scale=image.width()/row['width']
    bars=row.get('bars',[])
    xs=[n['x'] for n in notes if n['bar']==number and 'x' in n and n['row']==index]
    if (row.get('page') and number is not None and row.get('first_bar',0)<=number<=row.get('last_bar',-1)
            and len(bars)==row['last_bar']-row['first_bar']+2):
        k=number-row['first_bar']
        extra=round(1.25*row['space'])
        a=max(0,bars[k]-extra)
        z=min(row['width'],bars[k+1]+extra)
        image=image.copy(round(a*scale),0,round((z-a)*scale),image.height())
    elif xs:
        a=max((k for k in bars if k<min(xs)),default=0)
        z=min((k for k in bars if k>max(xs)),default=row['width'])
        extra=round(2*row['space'])
        a=max(0,a-extra)
        z=min(z+extra,row['width'])
        image=image.copy(round(a*scale),0,round((z-a)*scale),image.height())
    return QPixmap.fromImage(image)


def _measure(doc,idx,i):
    if not idx or i>=len(idx.printed):return None
    r=idx.printed[i]
    w,h=idx.pages[r.page]
    image=render_page(doc,r.page,1950)
    scale=image.width()/w
    a=max(0,r.left-2*r.space)
    b=max(0,r.top-5*r.space)
    z=min(w,r.right+2*r.space)
    y=min(h,r.bottom+5*r.space)
    return image.copy(round(a*scale),round(b*scale),round((z-a)*scale),round((y-b)*scale))


def _audio_bars(folder,meta):
    if meta.get('sheet_only'):return []
    plan=load_json(folder/'analysis/musical.json',{})
    if plan.get('xml_sha256')!=fingerprint(folder/'score.musicxml'):return []
    return plan.get('bars',[])


def _pitches(keys):
    return '、'.join(pitch_name(k) for k in keys[:10])+('…' if len(keys)>10 else '')


class SheetReview(QDialog):
    def __init__(self,detail):
        super().__init__(detail)
        self.resize(1000,614)
        self.setMinimumSize(760,498)
        self.is_pdf=detail.meta.get('mode')=='pdf'
        title='核对原 PDF' if self.is_pdf else '核对画面谱'
        self.setWindowTitle(title)
        self.folder=detail.folder
        self.info,self.stem=edition(self.folder,detail.meta)
        if not self.stem:raise ValueError('识谱记录已改变，请重新打开乐谱。')
        data=load_json(self.folder/'scorevideo/result.json',{})
        self.bars=data['bars']
        self.rows=data['rows']
        self.corrections=data.get('corrections',[])
        # An unavailable crop must not prevent opening or editing the score.
        try:
            valid=fingerprint(self.folder/'scorevideo/evidence.zip')==self.info.get('evidence_sha256')
        except OSError:valid=False
        if not valid:
            for r in self.rows:r['preview']=False
        self.notes=data['notes']
        self.digits=data['printed']
        self.orig=_audio_bars(self.folder,detail.meta)
        self.primary='waterfall' if detail.meta.get('visual_only') else 'audio'
        self.original_index=None
        self.target=None
        self.docs={}
        layout=box(QVBoxLayout,self,(22,19,22,18),14)
        count=sum(bool(b['issues']) for b in self.bars)
        self.skipped=[i for i,r in enumerate(self.rows) if r.get('skip')]
        status=f'共 {len(self.bars)} 小节   ·   {count} 小节待核对'
        if self.skipped:status+=f'   ·   {len(self.skipped)} 行未读出'
        self.only=QCheckBox('只看疑点')
        self.only.setEnabled(bool(count or self.skipped))
        self.only.setChecked(bool(count or self.skipped))
        self.only.toggled.connect(self.reload)
        layout.addLayout(row(label(title,22,INK,True),
                             label(status,13,MUTED),None,self.only))
        self.prev=button('上一小节',lambda:self.step(-1))
        self.next=button('下一小节',lambda:self.step(1))
        self.choice=QComboBox()
        self.choice.setAccessibleName('选择核对的小节')
        self.choice.setMinimumWidth(142)
        self.choice.currentIndexChanged.connect(self.show_bar)
        self.time=label('',13,MUTED,wrap=True)
        layout.addLayout(row(self.prev,self.choice,self.next,(self.time,1)))
        self.left=Picture()
        self.right=Picture()
        photos=row(gap=14)
        self.left_title=label('视频中的谱面',15,INK,True)
        self.right_title=label('画面识谱版',15,INK,True)
        for caption,picture in ((self.left_title,self.left),(self.right_title,self.right)):
            frame,inner=card((14,14,14,14),12)
            inner.addWidget(caption)
            inner.addWidget(picture,1)
            photos.addWidget(frame,1)
        layout.addLayout(photos,1)
        self.issues=label('',15,INK,True,wrap=True)
        self.details=label('',14,MUTED,wrap=True)
        self.details.setTextFormat(Qt.PlainText)
        layout.addWidget(self.issues)
        layout.addWidget(self.details)
        layout.addWidget(divider())
        self.original=button('定位演奏原稿',self.jump_original)
        self.locate=button('定位小节' if self.is_pdf else '定位画面谱',self.jump,'primary','scores')
        layout.addLayout(row(button('关闭',self.reject),None,self.original,self.locate))
        self.reload()
        self.finished.connect(self.release)

    def release(self,*args):
        for doc,index in self.docs.values():doc.close()
        self.docs.clear()

    def reload(self,*args):
        self.choice.blockSignals(True)
        self.choice.clear()
        for i,bar in enumerate(self.bars):
            if bar['issues'] or not self.only.isChecked():
                self.choice.addItem(f"第 {bar['number']} 小节",i)
        for j in self.skipped:
            self.choice.addItem(f'未读出 · 第 {j+1} 行',-j-1)
        self.choice.blockSignals(False)
        self.show_bar()

    def step(self,delta):
        self.choice.setCurrentIndex(self.choice.currentIndex()+delta)

    def source_label(self,strip,j,spans=None):
        if self.is_pdf:
            self.time.setText(f"原 PDF 第 {strip['page']} 页   ·   第 {strip['line']} 行")
            self.left_title.setText('原 PDF')
            return
        if spans:
            self.time.setText('光标经过  '+'、'.join(f'{a:.1f} – {b:.1f} 秒' if a!=b else f'{a:.1f} 秒'
                                                   for a,b in spans[:3]))
        else:self.time.setText('画面出现于 '+display_time(strip['start_s'])+' – '+display_time(strip['end_s']))
        self.left_title.setText(f'视频中的谱面   ·   第 {j+1} 行')

    def pdf(self,stem,index):
        if stem not in self.docs:
            doc=document(stem.with_suffix('.pdf'))
            try:idx=ScoreIndex(doc,stem.with_suffix('.musicxml'))
            except (RuntimeError,ValueError,IndexError,OSError):idx=None
            self.docs[stem]=doc,idx
        return _measure(*self.docs[stem],index)

    def show_bar(self,*args):
        i=self.choice.currentData()
        if i is None:return
        self.prev.setEnabled(self.choice.currentIndex()>0)
        self.next.setEnabled(self.choice.currentIndex()<self.choice.count()-1)
        self.locate.setEnabled(i>=0)
        if i<0:
            j=-i-1
            strip=self.rows[j]
            self.source_label(strip,j)
            self.right_title.setText('未写入乐谱')
            try:self.left.display(_crop(self.folder,strip,j,[],None))
            except (OSError,ValueError,KeyError,RuntimeError,zipfile.BadZipFile):self.left.display(None)
            self.right.display(None)
            self.right.setText('未能完整读出这一行')
            self.issues.setText(strip['skip'])
            self.details.setText('请对照原 PDF 检查这一行。' if self.is_pdf else '可对照左侧画面或演奏原稿检查此处。')
            self.original_index=None
            self.original.setVisible(False)
            return
        bar=self.bars[i]
        number=bar['number']
        j=bar['row']
        strip=self.rows[j]
        self.source_label(strip,j,bar.get('cursor_s'))
        self.right_title.setText(('识谱结果' if self.is_pdf else '画面识谱版')+f'   ·   第 {number} 小节')
        try:self.left.display(_crop(self.folder,strip,j,self.notes,number))
        except (OSError,ValueError,KeyError,RuntimeError,zipfile.BadZipFile):self.left.display(None)
        try:self.right.display(self.pdf(self.stem,i))
        except (OSError,ValueError,IndexError,RuntimeError):self.right.display(None)
        self.issues.setText('  ·  '.join(bar['issues']) or '此小节未发现明确冲突')
        self.original_index=None
        parts=[]
        if self.is_pdf:
            labels={'octave':'八度线终点','tie':'延音线','reattack':'同音再次起奏','accent':'重音','grace':'短倚音斜线'}
            fixed=list(dict.fromkeys(labels.get(c['kind'],'记号') for c in self.corrections if c['bar']==number))
            if fixed:parts.append('已根据原谱校正'+'、'.join(fixed)+'。')
        pitches={n['uid']:n['midi'] for n in self.notes if n['bar']==number}
        for source,title in [('audio','演奏'),('waterfall','音条')]:
            ref=bar.get(source)
            if not ref:continue
            msg=f"{title} {ref['start_s']:.2f} 秒 · 匹配 {ref['matched']} / {ref['total']} 个音"
            if ref['missing']:msg+='    谱上独有 '+_pitches([pitches[k] for k in ref['missing'] if k in pitches])
            if ref['extra']:msg+=f'    {title}独有 '+_pitches(ref['extra'])
            parts.append(msg)
            if self.orig and source==self.primary and ref['matched']:
                n=min(range(len(self.orig)),key=lambda k:abs(self.orig[k]['start_s']-ref['start_s']))
                if abs(self.orig[n]['start_s']-ref['start_s'])<.35:
                    self.original_index=n
                    self.original.setText(f"定位{title}原稿 · 第 {n+1} 小节")
        digits=[d for d in self.digits if d['bar']==number]
        if digits:parts.append(f'读到 {len(digits)} 处印刷指法候选，请对照原图确认。')
        if not parts:
            parts.append('可对照原 PDF 检查音符和时值。' if self.is_pdf else '此处没有可靠的演奏对应关系，可对照原图检查音符和时值。')
        self.details.setText('\n'.join(parts))
        self.original.setVisible(self.original_index is not None)

    def jump(self):
        index=self.choice.currentData()
        if index is None or index<0:return
        self.target=self.stem,index
        self.accept()

    def jump_original(self):
        if self.original_index is not None:
            self.target=self.folder/'score',self.original_index
            self.accept()
