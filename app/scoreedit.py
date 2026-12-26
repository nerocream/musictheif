"""Non-destructive editing of a piano MusicXML part.

Original XML note offsets are permanent identities, including rests and tied
continuations. New notes use fresh identities. Only modified measures and
explicit decisions are journalled. Screen, audition and export share the same
measures. No edits are applied to the user's input or to the original score.
"""
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import json
import os
import tempfile
import xml.etree.ElementTree as ET

from engine import fingerprint,publish_file
from fingering import review
from fingering.mapping import pitch, continuation

DURATIONS = {'whole':4, 'half':2, 'quarter':1, 'eighth':Fraction(1,2),
             '16th':Fraction(1,4), '32nd':Fraction(1,8), '64th':Fraction(1,16),
             '128th':Fraction(1,32), '256th':Fraction(1,64)}
UID = '_shipu'
FINGERS = {h+str(n) for h in 'LR' for n in range(1,6)}


def node(tag, value):
    e = ET.Element(tag)
    e.text = str(value)
    return e


def remove(element, *tags):
    for tag in tags:
        for child in element.findall(tag):
            element.remove(child)


def native_finger(e):
    finger = e.find('notations/technical/fingering')
    if finger is None or finger.text not in list('12345'):
        return ''
    return ('L' if finger.get('placement') == 'below' else 'R') + finger.text


def mark(e, finger):
    for tech in e.findall('notations/technical'):
        remove(tech,'fingering')
    if finger:
        marks = e.find('notations')
        if marks is None:
            marks = ET.SubElement(e,'notations')
        tech = marks.find('technical')
        if tech is None:
            tech = ET.SubElement(marks,'technical')
        ET.SubElement(tech,'fingering',placement='above' if finger[0]=='R' else 'below').text=finger[1]


def spelling(midi, flats):
    if not isinstance(midi,int) or not 21<=midi<=108:
        raise ValueError('音高超出钢琴范围 A0 – C8。')
    names = 'CDDEEFGGAABB' if flats else 'CCDDEFFGGAAB'
    step = names[midi%12]
    alter = midi%12-{'C':0,'D':2,'E':4,'F':5,'G':7,'A':9,'B':11}[step]
    p = ET.Element('pitch')
    p.append(node('step',step))
    if alter:
        p.append(node('alter',alter))
    p.append(node('octave',midi//12-1))
    return p


def key_alter(fifths, step):
    order = 'FCGDAEB' if fifths>=0 else 'BEADGCF'
    return (1 if fifths>0 else -1) if step in order[:abs(fifths)] else 0


def accidentals(m, fifths):
    # MusicXML pitch/alter is the sounding pitch. An explicit accidental
    # governs the printed glyph. Recalculate in time order across voices
    # so a new sharp is also cancelled on the following natural.
    memory = {}
    names = {-2:'flat-flat',-1:'flat',0:'natural',1:'sharp',2:'double-sharp'}
    for n in sorted(scan(m,0)[0],key=lambda n:n.start):
        e = n.elem
        if n.rest or not n.visible:
            continue
        step = e.findtext('pitch/step')
        key = n.staff,step,e.findtext('pitch/octave')
        alter = int(e.findtext('pitch/alter','0'))
        before = memory.get(key,key_alter(fifths,step))
        if n.tied_in or alter not in names:
            continue
        memory[key] = alter
        if alter==before or e.find('accidental') is not None:
            continue
        at = next((j for j,x in enumerate(e) if x.tag in
                   ('time-modification','stem','notehead','staff','beam','notations','lyric')),len(e))
        e.insert(at,node('accidental',names[alter]))


def as_pitch(e, midi, flats):
    pos = e.find('pitch')
    if pos is None:
        pos = e.find('rest')
    if pos is None:
        raise ValueError('此记谱符号不能改为钢琴音。')
    target = spelling(midi,flats)
    e.insert(list(e).index(pos),target)
    e.remove(pos)
    remove(e,'accidental')
    e.attrib.pop('print-object',None)


@dataclass
class Context:
    number: str
    attributes: ET.Element
    divisions: int
    fifths: int
    tempo: float
    seconds: float
    clock: list

    def elapsed(self, ticks):
        start,seconds,rate=next((p for p in reversed(self.clock) if p[0]<=ticks),self.clock[0])
        return seconds+(ticks-start)*rate


def tempo_map(measure,divisions,prior):
    """Resolve the playback cursor even when a bar contains several tempos."""
    cursor=0
    tempo={0:prior}
    for item in measure:
        if item.tag=='direction':
            offset=cursor+int(float(item.findtext('offset','0')))
            sound=item.find('sound[@tempo]')
        elif item.tag=='sound':
            offset=cursor
            sound=item
        else:
            if item.tag in ('note','backup','forward') and item.find('chord') is None:
                cursor+=int(item.findtext('duration','0'))*(-1 if item.tag=='backup' else 1)
            continue
        if sound is not None and sound.get('tempo'):
            tempo[max(offset,0)]=max(1.,float(sound.get('tempo')))
    points=[]
    seconds=0.
    for tick,bpm in sorted(tempo.items()):
        if points:
            seconds+=(tick-points[-1][0])*points[-1][2]
        points.append((tick,seconds,60/bpm/divisions))
    return points,tempo[0],tempo[max(tempo)]


@dataclass
class Note:
    uid: int
    bar: int
    elem: ET.Element
    start: int
    length: int
    staff: int
    voice: str
    midi: int | None
    anchor: int

    @property
    def rest(self):
        return self.midi is None

    @property
    def name(self):
        if self.rest:
            return '休'
        alt = self.elem.findtext('pitch/alter','0')
        sign = {'-1':'♭','1':'♯','2':'𝄪','-2':'𝄫'}.get(alt,'')
        return self.elem.findtext('pitch/step')+sign+self.elem.findtext('pitch/octave')

    @property
    def visible(self):
        return self.elem.get('print-object') != 'no'

    @property
    def tied_in(self):
        return continuation(self.elem)

    @property
    def tied_out(self):
        return (self.elem.find("tie[@type='start']") is not None or
                self.elem.find("notations/tied[@type='start']") is not None)

    @property
    def tuplet(self):
        return self.elem.find('time-modification') is not None

    @property
    def simple(self):
        return (self.length>0 and not self.tuplet and not self.tied_in and not self.tied_out
                and self.elem.find('grace') is None)


def scan(measure, index):
    """Read the MusicXML cursor, including independent voices and chords."""
    notes = []
    cursor = start = end = 0
    anchor = None
    for e in measure:
        if e.tag in ('backup','forward'):
            cursor += int(e.findtext('duration','0'))*(-1 if e.tag=='backup' else 1)
            end = max(end,cursor)
            anchor = None
        elif e.tag=='note':
            uid = int(e.get(UID))
            length = int(e.findtext('duration','0'))
            if e.find('chord') is None:
                anchor = uid
                start = cursor
                cursor += length
                end = max(end,cursor)
            elif anchor is None:
                raise ValueError('和弦缺少起始音，无法可靠编辑。')
            val = pitch(e) if e.find('pitch') is not None else None
            notes.append(Note(uid,index,e,start,length,int(e.findtext('staff','1')),
                              e.findtext('voice','1'),val,anchor))
    return notes,end


def _attributes(previous, measure):
    attr = deepcopy(previous)
    for changes in measure.findall('attributes'):
        for element in changes:
            if element.tag not in ('key','staves','divisions','time','clef','transpose'):
                continue
            for old in attr.findall(element.tag):
                if old.get('number')==element.get('number'):
                    attr.remove(old)
            attr.append(deepcopy(element))
    return attr


def _write(path, data):
    """Publish a complete JSON snapshot, even if the user quits between edits."""
    path.parent.mkdir(exist_ok=True,parents=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix='.edit-',suffix='.tmp')
    try:
        with os.fdopen(handle,'w',encoding='utf8') as f:
            json.dump(data,f,ensure_ascii=False,allow_nan=False,separators=(',',':'))
        publish_file(temp,path)
    finally:
        Path(temp).unlink(missing_ok=True)


@dataclass
class Action:
    before: dict
    after: dict
    source: int | None
    target: int | None
    name: str
    diff_id: object = None


class Notation:
    """A printed version has its own notes and timing, without a draft journal."""
    def __init__(self, root):
        self.root = root
        parts = self.root.findall('part')
        if len(parts)!=1 or not parts[0].findall('measure'):
            raise ValueError('内置编辑支持单个钢琴声部的 MusicXML。多乐器总谱请在 MuseScore 中打开。')
        self.part = parts[0]
        self.original = self.part.findall('measure')
        self.bars = self.original[:]
        self.contexts = []
        self.groups = {}
        self.notes = {}
        self.spans = []
        self._ties = None
        self.by_bar = []
        self.undo = []
        self.redo = []
        self.generation = 0
        counter = 0
        attributes = ET.Element('attributes')
        t,bpm = 0.,120.
        for i,m in enumerate(self.bars):
            attributes = _attributes(attributes,m)
            div = int(attributes.findtext('divisions','1'))
            if div<=0 or int(attributes.findtext('staves','1'))>2:
                raise ValueError('内置编辑支持一至两行谱表的钢琴谱。')
            for e in m.findall('note'):
                if e.find('unpitched') is not None:
                    raise ValueError('打击乐谱请在 MuseScore 中编辑。')
                e.set(UID,str(counter))
                counter += 1
            points,opening,bpm=tempo_map(m,div,bpm)
            self.contexts.append(Context(m.get('number',str(i+1)),attributes,div,
                                         int(attributes.findtext('key/fifths','0')),opening,t,points))
            notes,end = scan(m,i)
            self.spans.append(end)
            self.by_bar.append(notes)
            t += self.contexts[-1].elapsed(end)
        self.base_count = self.next_id = counter


    def tie_edges(self):
        if self._ties is None:
            self._ties=self._tie_edges()
        return self._ties

    def _tie_edges(self):
        """Match tie endpoints by exact printed time, even when a voice changes.

        Normalize the end of a measure to the next downbeat. A cross-voice
        match must be unique in both directions. Same-voice unisons need a
        unique counterpart in that voice and staff as well.
        """
        before,after={},{}
        incoming,outgoing={},{}
        from itertools import chain
        for n in chain.from_iterable(self.by_bar):
            if n.rest or n.length<=0:
                continue
            if n.tied_in:
                incoming.setdefault((n.bar,n.start,n.midi),[]).append(n)
            if n.tied_out:
                bar,end=n.bar,n.start+n.length
                if end==self.spans[bar]:
                    bar,end=bar+1,0
                outgoing.setdefault((bar,end,n.midi),[]).append(n)
        for when,left in outgoing.items():
            right=incoming.get(when,[])
            if len(left)==len(right)==1:
                a,b=left[0],right[0]
                before[b.uid],after[a.uid]=a,b
                continue
            for a in left:
                pair=[b for b in right if (b.staff,b.voice)==(a.staff,a.voice)]
                if len(pair)==1 and sum((n.staff,n.voice)==(a.staff,a.voice) for n in left)==1:
                    b=pair[0]
                    before[b.uid],after[a.uid]=a,b
        return before,after


def matching_feedback(folder,report):
    """Check both sides of the audition before displaying or merging it."""
    if (not isinstance(report,dict) or report.get('status')!='improved'
            or report.get('schema')!=1):return False
    keys={'base_xml':'score.musicxml','sha256':'feedback/score.musicxml'}
    midi={'base_midi':'performance.mid','base_playback':'score.mid',
          'playback_sha256':'feedback/score.mid'}
    if any(k in report for k in midi):keys.update(midi)
    try:
        return all(report.get(k)==fingerprint(folder/name) for k,name in keys.items())
    except OSError:
        return False


class Score(Notation):
    def __init__(self, folder):
        self.folder = Path(folder)
        self.source = self.folder/'score.musicxml'
        self.digest = fingerprint(self.source)
        super().__init__(ET.parse(self.source).getroot())
        self._index()
        self.base_bar = {uid:n.bar for uid,n in self.notes.items()}
        self.recorded = self._recorded_times()
        self.has_video = (self.folder/'vision/fingering.json').is_file()
        self.path = self.folder/('vision' if self.has_video else 'editing')/'decisions.json'
        self.saved = self._fingerprint()
        self.rows_by_id = {}
        if self.has_video:
            self.report,self.state = review.load(self.folder)
            for r in self.report['notes']:
                spot = r.get('score') or {}
                uid = spot.get('xml_index')
                if uid is None:
                    continue
                n = self.notes.get(uid)
                if (not n or n.midi!=r['midi'] or uid in self.rows_by_id or
                        str(spot.get('bar'))!=self.contexts[n.bar].number):
                    raise ValueError('原始音符和录像定位不符，请重新分析。')
                self.rows_by_id[uid] = r
        else:
            self.report = dict(notes=[],differences=[])
            self.state = review.read_json(self.path) if self.saved else dict(labels={},changes=[])
        self.bar_rows = {}
        if (self.folder/'waterfall/events.json').is_file():
            from waterfall.review import attach
            self.bar_rows = attach(self.folder,self.report,self.digest)
        self.base_labels = {n.uid:native_finger(n.elem) for n in self.notes.values()
                            if n.elem.find('.//fingering') is not None}
        if (not isinstance(self.state,dict) or not isinstance(self.state.get('changes',[]),list)
                or any(not isinstance(self.state.get(key,{}),dict) for key in ('labels','manual','measures'))):
            raise ValueError('工作稿记录不完整，已保留原文件。请从备份恢复工作稿。')
        self.state.setdefault('labels',{})
        self.state.setdefault('changes',[])
        self.state.setdefault('manual',{})
        self.state.setdefault('measures',{})
        if self.state.get('base_xml',self.digest)!=self.digest or self.state.get('editor',1)!=1:
            raise ValueError('原谱或编辑记录版本已改变，已保留原有修改。请重新导入乐谱。')
        self.state.update(base_xml=self.digest,editor=1)
        if any(v and v not in FINGERS for key in ('labels','manual') for v in self.state[key].values()):
            raise ValueError('编辑记录中的指法无效。')
        if self.state['measures']:
            self._replace(self.state['measures'],self.state)

    def _fingerprint(self):
        return fingerprint(self.path) if self.path.exists() else None

    def _recorded_times(self):
        """Use the measured attacks of newer tasks when the raw layout matches."""
        folder=self.folder/'analysis'
        raw=folder/'articulation.json'
        if not raw.is_file():return {}
        try:
            plan=review.read_json(folder/'musical.json')
            if plan.get('xml_sha256')!=self.digest:return {}
            return {r['xml_index']:float(r['onset_s']) for r in review.read_json(raw)
                    if r.get('xml_index') in self.notes and self.notes[r['xml_index']].midi==r['midi']}
        except (OSError,AttributeError,KeyError,ValueError,TypeError):
            return {}

    def _index(self):
        self.notes = {}
        self.groups = {}
        self._ties = None
        for notes in self.by_bar:
            for n in notes:
                if n.uid in self.notes or n.uid<0:
                    raise ValueError('编辑记录含重复或无效的音符编号。')
                self.notes[n.uid] = n
                self.groups.setdefault(n.anchor,[]).append(n)
        self.next_id = max(self.next_id,max(self.notes,default=-1)+1)

    def _replace(self, keys, state):
        staged = []
        for key in keys:
            i = int(key)
            if not 0<=i<len(self.original):
                raise ValueError('小节编号已失效。')
            xml = state['measures'].get(str(i))
            m = ET.fromstring(xml) if xml else self.original[i]
            notes,span = scan(m,i)
            if (m.tag!='measure' or m.get('number')!=self.original[i].get('number') or
                    any(self.base_bar.get(n.uid,i)!=i for n in notes) or span!=self.spans[i]):
                raise ValueError('小节时长或音符位置不一致，已中止修改。')
            staged.append((i,m,notes))
        for i,m,notes in staged:
            self.bars[i] = m
            self.by_bar[i] = notes
        if staged:
            self._index()

    def _transition(self, state):
        old = self.state
        a,b = old['measures'],state['measures']
        changed = [k for k in a.keys()|b.keys() if a.get(k)!=b.get(k)]
        if fingerprint(self.source)!=self.digest:
            raise ValueError('原谱已更新，请重新打开乐谱。已保留现有编辑记录。')
        if self.saved!=self._fingerprint():
            raise ValueError('另一窗口已保存这首乐谱，请重新打开它，避免覆盖已有修改。')
        try:
            self._replace(changed,state)
            _write(self.path,state)
        except Exception:
            self._replace(changed,old)
            raise
        self.saved = self._fingerprint()
        self.state = state
        self.generation += 1

    def _commit(self, name, source, target, *, bars=None, changes=None, fingers=None, diff_id=None,
                keep_timing=False):
        from datetime import datetime
        new = self.state.copy()
        if bars:
            measures = new['measures'].copy()
            for i,m in bars.items():
                # Keep measured chords in the same bar when other notes change.
                # A verified playback edition carries its own matching offsets.
                if not keep_timing and (m.find('note[@attack]') is not None or
                                      m.find('note[@release]') is not None):
                    after,_=scan(m,i)
                    def signature(notes):
                        return [(n.uid,n.midi,n.start,n.length,n.tied_in,n.tied_out,n.staff,n.voice)
                                for n in notes]
                    groups={}
                    for n in after:
                        groups.setdefault(n.anchor,[]).append(n)
                    for anchor,group in groups.items():
                        if signature(group)==signature(self.groups.get(anchor,())):continue
                        for n in group:
                            ident=n.elem.get('id','')
                            if ident.startswith(('shipu-strike-','shipu-keyup-')):
                                n.elem.attrib.pop('id',None)
                                n.elem.attrib.pop('attack' if ident.startswith('shipu-strike-') else 'release',None)
                xml = ET.tostring(m,encoding='unicode')
                if xml == ET.tostring(self.original[i],encoding='unicode'):
                    measures.pop(str(i),None)
                else:
                    measures[str(i)] = xml
            new['measures'] = measures
        if changes is not None:
            new['changes'] = changes
        if fingers:
            for uid,value in fingers.items():
                field,key = self.label_key(uid)
                data = new[field].copy()
                if value is None:
                    data.pop(key,None)
                else:
                    data[key] = value
                new[field] = data
        if new==self.state:
            return target
        new['updated'] = datetime.now().astimezone().isoformat()
        action = Action(self.state,new,source,target,name,diff_id)
        self._transition(new)
        self.undo.append(action)
        del self.undo[:-200]
        self.redo.clear()
        return target

    def travel(self, forward=False):
        prev,nxt = (self.redo,self.undo) if forward else (self.undo,self.redo)
        if not prev:
            return None
        action = prev[-1]
        self._transition(action.after if forward else action.before)
        nxt.append(prev.pop())
        return action

    def apply_feedback(self, *, preview=False, skip_conflicts=False):
        """Merge a verified playback variant in one undo step, preserving other edits."""
        package = self.folder/'feedback'
        source = package/'score.musicxml'
        report = review.read_json(package/'result.json')
        if not matching_feedback(self.folder,report) or self.digest!=report.get('base_xml'):
            raise ValueError('回放优化版与原谱不再匹配，已保留工作稿。')
        part = ET.parse(source).getroot().findall('part')
        if len(part)!=1 or len(part[0].findall('measure'))!=len(self.original):
            raise ValueError('回放优化版的谱表结构与原谱不符。')
        ids = report.get('note_ids',[])
        elements = part[0].findall('measure/note')
        if (len(ids)!=len(elements) or any(type(k)!=int or k<0 for k in ids)
                or len(set(ids))!=len(ids)):
            raise ValueError('回放优化版的音符编号不完整。')
        for e,uid in zip(elements,ids):
            e.set(UID,str(uid))
        affected = {str(a['bar']) for a in report['accepted']}
        bars,conflicts = {},[]
        first = last = None
        def same(a,b):
            return ET.canonicalize(ET.tostring(a,encoding='unicode'),strip_text=True)==ET.canonicalize(
                ET.tostring(b,encoding='unicode'),strip_text=True)
        for i,m in enumerate(part[0].findall('measure')):
            if m.get('number') not in affected:
                continue
            notes,span = scan(m,i)
            if span!=self.spans[i] or m.get('number')!=self.contexts[i].number or not notes:
                raise ValueError('优化版的小节定位已改变。')
            if same(m,self.bars[i]):
                continue
            remaining = {n.uid for n in notes if not n.rest}
            if (str(i) in self.state['measures'] or
                    any(n.uid in self.notes and self.notes[n.uid].bar!=i for n in notes) or
                    any(n.uid not in remaining and self.label(n.uid) for n in self.by_bar[i] if not n.rest)):
                conflicts.append(m.get('number'))
                continue
            if first is None:
                first = self.by_bar[i][0].uid
                last = next((n.uid for n in notes if not n.rest),notes[0].uid)
            bars[i] = m
        if preview:
            return len(bars),conflicts
        if conflicts and (not skip_conflicts or not bars):
            raise ValueError('第 '+'、'.join(conflicts)+' 小节已有编辑，已保留工作稿。')
        if not bars:
            raise ValueError('工作稿已包含这些回放调整。')
        return self._commit('回放优化',first,last,bars=bars,keep_timing=True)

    def label_key(self, uid):
        row = self.rows_by_id.get(uid)
        return ('labels',str(row['input_id'])) if row else ('manual',str(uid))

    def choice(self, uid):
        field,key = self.label_key(uid)
        return self.state[field].get(key)

    def label(self, uid):
        choice = self.choice(uid)
        return self.base_labels.get(uid,'') if choice is None else choice

    def set_finger(self, uid, value):
        n = self.notes[uid]
        if n.rest or n.tied_in or (value and value not in FINGERS):
            raise ValueError('请选择可起音的音符，再标注指法。')
        return self._commit('指定指法' if value else '清除指法',uid,uid,fingers={uid:value})

    def toggle_difference(self, entry):
        uid = (entry.get('score') or {}).get('xml_index')
        changes = self.state['changes'][:]
        key = entry['id']
        if key in changes:
            changes.remove(key)
        else:
            changes.append(key)
        return self._commit('标记 MIDI 差异',uid,uid,changes=changes,diff_id=key)

    def _allocate(self):
        uid = self.next_id
        self.next_id += 1
        return uid

    def _linked(self, n):
        if not (n.tied_out or n.tied_in):
            return [n]
        before,after=self.tie_edges()
        chain=[n]
        while chain[-1].tied_in:
            previous=before.get(chain[-1].uid)
            if previous is None:
                raise ValueError('延音线起点不明确，请在 MuseScore 核对。')
            chain.append(previous)
        chain.reverse()
        while chain[-1].tied_out:
            following=after.get(chain[-1].uid)
            if following is None:
                raise ValueError('延音线终点不明确，请在 MuseScore 核对。')
            chain.append(following)
        return chain

    def attack(self, uid):
        n = self.notes[uid]
        return self._linked(n)[0].uid if n.tied_in else uid

    def seconds(self, n):
        ctx = self.contexts[n.bar]
        return self.recorded.get(n.uid,ctx.seconds+ctx.elapsed(n.start))

    def _check_pitch(self, n, midi):
        if any(other.midi==midi and other.uid!=n.uid for other in self.groups[n.anchor]):
            raise ValueError('和弦中已有这个音。')

    def set_pitch(self, uid, midi, *, flat=None):
        n = self.notes[uid]
        if midi==n.midi and flat is None:
            return uid
        bars = {}
        if n.rest and (n.elem.find("rest[@measure='yes']") is not None or n.elem.find('type') is None):
            return self._fill_measure(n,midi)
        for item in self._linked(n):
            self._check_pitch(item,midi)
            if item.bar not in bars:
                bars[item.bar] = deepcopy(self.bars[item.bar])
            e = find(bars[item.bar],item.uid)
            as_pitch(e,midi,self.contexts[item.bar].fifths<0 if flat is None else flat)
        return self._commit('填入音符' if n.rest else '修改音高',uid,uid,bars=bars)

    def _fill_measure(self, n, midi):
        ctx = self.contexts[n.bar]
        m = deepcopy(self.bars[n.bar])
        old = find(m,n.uid)
        index = list(m).index(old)
        m.remove(old)
        pieces = self._rests(n,n.length)
        for j,e in enumerate(pieces):
            m.insert(index+j,e)
        pieces[0].set(UID,str(n.uid))
        as_pitch(pieces[0],midi,ctx.fifths<0)
        return self._commit('填入音符',n.uid,n.uid,bars={n.bar:m})

    def insert(self, uid, midi):
        n = self.notes[uid]
        if n.rest:
            return self.set_pitch(uid,midi)
        if midi==n.midi:
            raise ValueError('和弦中已有这个音。')
        self._check_pitch(n,midi)
        anchor = self.groups[n.anchor][0]
        if not anchor.length:
            raise ValueError('装饰音请在 MuseScore 中编辑。')
        m = deepcopy(self.bars[n.bar])
        new_id = self._allocate()
        e = ET.Element('note',{UID:str(new_id)})
        ET.SubElement(e,'chord')
        e.append(spelling(midi,self.contexts[n.bar].fifths<0))
        for child in anchor.elem:
            if child.tag in ('duration','voice','type','dot','time-modification','stem','staff'):
                e.append(deepcopy(child))
        last = find(m,self.groups[n.anchor][-1].uid)
        m.insert(list(m).index(last)+1,e)
        return self._commit('添加和弦音',uid,new_id,bars={n.bar:m})

    def _detach(self, m, item):
        """Remove exactly one pitch, preserving the source voice's cursor."""
        e = find(m,item.uid)
        group = self.groups[item.anchor]
        if len(group)>1:
            survivor = group[1] if item.uid==item.anchor else group[0]
            if item.uid==item.anchor:
                heir = find(m,survivor.uid)
                if survivor.length!=item.length:
                    raise ValueError('和弦内时值不同，请在 MuseScore 调整。')
                remove(heir,'chord')
                transfer_group_marks(e,heir)
            m.remove(e)
            return survivor.uid
        if not item.length:
            raise ValueError('装饰音请在 MuseScore 中删除。')
        # A new rest must never inherit a prior decision or video match.
        rest_id = self._allocate()
        rest = ET.Element('note',{UID:str(rest_id)})
        ET.SubElement(rest,'rest')
        for el in e:
            if el.tag in ('duration','voice','type','dot','time-modification','staff'):
                rest.append(deepcopy(el))
        transfer_group_marks(e,rest,beams=False)
        m.insert(list(m).index(e),rest)
        m.remove(e)
        unbeam(m,item.voice)
        return rest_id

    def delete(self, uid):
        n = self.notes[uid]
        if n.rest:
            raise ValueError('这是休止符，可点击琴键在此处填音。')
        bars,fingers = {},{}
        target = uid
        for item in self._linked(n):
            if item.bar not in bars:
                bars[item.bar] = deepcopy(self.bars[item.bar])
            fingers[item.uid] = None
            survivor = self._detach(bars[item.bar],item)
            if item.uid==uid:
                target = survivor
        if sum(not item.rest for item in self.notes.values())<=len(fingers):
            raise ValueError('请至少保留一个音符。')
        return self._commit('删除音符',uid,target,bars=bars,fingers=fingers)

    def voices(self, n):
        """Use MusicXML voice numbers already present in this piano part."""
        staves=int(self.contexts[n.bar].attributes.findtext('staves','1'))
        result=[]
        for staff in range(1,staves+1):
            ids=[str(4*(staff-1)+v) for v in (1,2)]
            ids.extend(q.voice for q in self.by_bar[n.bar] if q.staff==staff and q.voice not in ids)
            for voice in ids:
                number=(int(voice)-1)%4+1 if voice.isdigit() else voice
                title=('上谱表' if staff==1 else '下谱表') if staves==2 else '谱表'
                result.append((title+' · 声部 '+str(number),(staff,voice)))
        return result

    def move(self,uid,staff,voice):
        """Move a single onset to a matching chord, rest or unused voice."""
        n=self.notes[uid]
        if (staff,voice)==(n.staff,n.voice):return uid
        if (staff,voice) not in [v for _,v in self.voices(n)] or not n.simple or n.rest:
            raise ValueError('请选择常规音符移动谱表或声部。')
        if any(not q.simple or q.length!=n.length for q in self.groups[n.anchor]):
            raise ValueError('连音或复杂和弦请在 MuseScore 调整。')
        lane=[q for q in self.by_bar[n.bar] if q.staff==staff and q.voice==voice and q.uid==q.anchor]
        overlaps=[q for q in lane if q.start<n.start+n.length and n.start<q.start+q.length]
        m=deepcopy(self.bars[n.bar])
        dest=deepcopy(n.elem)
        self._detach(m,n)
        remove(dest,'beam','stem','chord','accidental')
        v=dest.find('voice')
        if v is None:
            v=node('voice',voice)
            dest.insert(list(dest).index(dest.find('duration'))+1,v)
        v.text=voice
        if dest.find('staff') is not None:dest.find('staff').text=str(staff)
        if not lane:
            # A separate cursor pass avoids changing any existing voice.
            if any(q.voice==voice and q.staff!=staff for q in self.by_bar[n.bar]):
                raise ValueError('目标声部跨越两行谱表，请选择其他声部。')
            pos=next((j for j,e in enumerate(m) if e.tag=='barline' and e.get('location','right')=='right'),len(m))
            cursor=sum(int(e.findtext('duration','0'))*(-1 if e.tag=='backup' else 1)
                       for e in list(m)[:pos] if e.tag in ('forward','backup','note') and e.find('chord') is None)
            items=[]
            if cursor:
                back=ET.Element('backup')
                back.append(node('duration',cursor))
                items.append(back)
            lane_note=Note(uid,n.bar,dest,n.start,n.length,staff,voice,n.midi,uid)
            before=self._rests(lane_note,n.start)
            after=self._rests(lane_note,self.spans[n.bar]-n.start-n.length)
            for rest in before+after:rest.set('print-object','no')
            items.extend([*before,dest,*after])
            for j,e in enumerate(items):m.insert(pos+j,e)
        elif len(overlaps)==1 and overlaps[0].simple:
            q=overlaps[0]
            if q.rest and q.start<=n.start and q.start+q.length>=n.start+n.length:
                if q.elem.find('notations') is not None:
                    raise ValueError('目标休止符有演奏标记，请选择其他声部。')
                old=find(m,q.uid)
                pos=list(m).index(old)
                m.remove(old)
                items=self._rests(q,n.start-q.start)+[dest]+self._rests(q,q.start+q.length-n.start-n.length)
                if not q.visible:
                    for part in items:
                        if part is not dest:part.set('print-object','no')
                for j,e in enumerate(items):m.insert(pos+j,e)
            elif not q.rest and q.start==n.start and q.length==n.length:
                self._check_pitch(q,n.midi)
                if q.midi==n.midi:raise ValueError('目标和弦已含这个音。')
                dest.insert(0,ET.Element('chord'))
                anchor=find(m,self.groups[q.uid][-1].uid)
                m.insert(list(m).index(anchor)+1,dest)
            else:
                raise ValueError('目标节奏不同，请选择空闲的声部。')
        else:
            raise ValueError('这个位置已有其他节奏，请选择空闲的声部。')
        moved=next(q for q in scan(m,n.bar)[0] if q.uid==uid)
        if (moved.start,moved.length,moved.staff,moved.voice)!=(n.start,n.length,staff,voice):
            raise ValueError('不能保持原有的起音位置，请另选声部。')
        return self._commit('移动谱表与声部',uid,uid,bars={n.bar:m})

    def _rests(self, source, length):
        """Fill a free span without rounding or moving any following note."""
        div = self.contexts[source.bar].divisions
        options = []
        for name,beats in DURATIONS.items():
            for dotted in (False, True):
                ticks = beats*div*(Fraction(3,2) if dotted else 1)
                if ticks==int(ticks):
                    options.append((int(ticks),name,dotted))
        result = []
        for ticks,name,dotted in sorted(options,reverse=True):
            while length>=ticks:
                if len(result)>128:
                    raise ValueError('休止时段异常，无法自动拆分。')
                e = ET.Element('note',{UID:str(self._allocate())})
                ET.SubElement(e,'rest')
                e.append(node('duration',ticks))
                e.append(node('voice',source.voice))
                e.append(node('type',name))
                if dotted:
                    ET.SubElement(e,'dot')
                if source.elem.find('staff') is not None:
                    e.append(node('staff',source.staff))
                result.append(e)
                length -= ticks
        if length:
            raise ValueError('剩余时值无法准确表示，请选择其他时值。')
        return result

    def duration(self, uid, kind, dotted=False):
        n = self.notes[uid]
        group = self.groups[n.anchor]
        if kind not in DURATIONS:
            raise ValueError('不支持这种时值。')
        if not all(q.simple and q.length==n.length for q in group):
            raise ValueError('连音、延音或复杂和弦的时值请在 MuseScore 调整。')
        length = DURATIONS[kind]*self.contexts[n.bar].divisions*(Fraction(3,2) if dotted else 1)
        if int(length)!=length:
            raise ValueError('当前乐谱的计时精度不支持此时值。')
        if length==n.length and n.elem.findtext('type')==kind and len(n.elem.findall('dot'))==int(dotted):
            return uid
        m = deepcopy(self.bars[n.bar])
        remaining = n.length-int(length)
        last = find(m,group[-1].uid)
        index = list(m).index(last)+1
        while remaining<0:
            if index==len(m) or m[index].tag!='note':
                raise ValueError('后方没有足够的休止符，不能覆盖下一音或跨越小节。')
            rest = self.notes[int(m[index].get(UID))]
            if not (rest.rest and rest.voice==n.voice and rest.staff==n.staff and
                    rest.simple and rest.visible and rest.elem.find('notations') is None):
                raise ValueError('后方没有足够的休止符，不能覆盖下一音或其他声部。')
            remaining += rest.length
            m.remove(m[index])
        # Reuse the free span generated by an earlier shortening. Repeated
        # dot changes should not leave a trail of tiny, adjacent rests.
        while remaining>0 and not n.rest and index<len(m) and m[index].tag=='note':
            rest=self.notes[int(m[index].get(UID))]
            if not (rest.rest and rest.uid>=self.base_count and rest.voice==n.voice
                    and rest.staff==n.staff and rest.simple and rest.elem.find('notations') is None):
                break
            remaining+=rest.length
            m.remove(m[index])
        for q in group:
            e = find(m,q.uid)
            e.find('duration').text = str(int(length))
            rest = e.find('rest')
            if rest is not None:
                rest.attrib.pop('measure',None)
            remove(e,'dot')
            typ = e.find('type')
            if typ is None:
                typ = node('type',kind)
                at = next((j for j,x in enumerate(e) if x.tag in ('staff','beam','notations','stem')),len(e))
                e.insert(at,typ)
            typ.text = kind
            if dotted:
                e.insert(list(e).index(typ)+1,ET.Element('dot'))
        if remaining:
            for j,e in enumerate(self._rests(n,remaining)):
                m.insert(index+j,e)
        unbeam(m,n.voice)
        return self._commit('调整和弦时值' if len(group)>1 else '调整时值',uid,uid,bars={n.bar:m})

    def view_measure(self, i, preview=False):
        m = deepcopy(self.bars[i])
        if str(i) in self.state['measures']:
            accidentals(m,self.contexts[i].fifths)
        for e in m.findall('note'):
            uid = int(e.attrib.pop(UID))
            if preview:
                e.set('id','sp'+str(uid))
            value = self.choice(uid)
            if value is not None:
                mark(e,value)
        return m

    def excerpt(self, start, end):
        # Reconstitute the prevailing clefs, meter and key at the start
        # of a short standalone system. Keep the source and its layout intact.
        root = ET.Element('score-partwise',version='4.0')
        listing = ET.SubElement(root,'part-list')
        ET.SubElement(ET.SubElement(listing,'score-part',id='P1'),'part-name')
        part = ET.SubElement(root,'part',id='P1')
        for i in range(start,end):
            m = self.view_measure(i,preview=True)
            remove(m,'print')
            if i==start:
                first = m.find('attributes')
                if first is not None and not any(e.tag=='note' for e in list(m)[:list(m).index(first)]):
                    m.remove(first)
                m.insert(0,deepcopy(self.contexts[i].attributes))
            part.append(m)
        return ET.tostring(root,encoding='unicode')

    def write(self, path):
        if fingerprint(self.source)!=self.digest or self.saved!=self._fingerprint():
            raise ValueError('原谱或编辑记录已更新，请重新打开。')
        doc = deepcopy(self.root)
        part = doc.find('part')
        original = part.findall('measure')
        for i,m in enumerate(original):
            part.remove(m)
            part.append(self.view_measure(i))
        content = ET.tostring(doc,encoding='utf-8',xml_declaration=True)
        with Path(path).open('xb') as fp:
            fp.write(content)
        return len(doc.findall('.//note/notations/technical/fingering'))

    @property
    def modified(self):
        return any(self.state[k] for k in ('measures','manual','labels'))

    def export(self, emit=lambda _:None):
        """An incomplete render must never appear in the reader's versions."""
        from engrave import render
        from fingering.writer import new_revision
        if not self.modified:
            raise ValueError('还没有谱面修改。')
        saved=self.saved
        with tempfile.TemporaryDirectory(dir=self.folder,prefix='export-') as td:
            out=new_revision(Path(td),'revisions')
            xml=out/'score.musicxml'
            total=self.write(xml)
            info=render(out,emit,expected_fingers=total,include_midi=True)
            info.update(sha256=fingerprint(xml),base_xml=self.digest,decisions=saved,
                        note_ids=[n.uid for notes in self.by_bar for n in notes])
            _write(out/'edits.json',self.state)
            _write(out/'result.json',info)
            if (saved!=self.saved or saved!=self._fingerprint() or fingerprint(self.source)!=self.digest):
                raise ValueError('导出期间原谱或编辑记录已更新，请重新打开后再导出。')
            root=self.folder/'revisions'
            root.mkdir(exist_ok=True)
            return out.rename(root/out.name)


def find(m, uid):
    e = m.find(f"note[@{UID}='{uid}']")
    if e is None:
        raise ValueError('音符已不存在。')
    return e


def transfer_group_marks(source, target, beams=True):
    if beams:
        for beam in source.findall('beam'):
            at = next((j for j,x in enumerate(target) if x.tag in ('notations','lyric')),len(target))
            target.insert(at,deepcopy(beam))
    for tuplet in source.findall('notations/tuplet'):
        marks = target.find('notations')
        if marks is None:
            marks = ET.SubElement(target,'notations')
        marks.append(deepcopy(tuplet))


def unbeam(measure, voice):
    # A stale begin/end pair can cross a new rest or survive a duration
    # change. Let both engravers regroup this voice, leaving the others alone.
    for e in measure.findall('note'):
        if e.findtext('voice','1')==voice:
            remove(e,'beam')
