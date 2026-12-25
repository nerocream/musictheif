"""Apply reviewed edits to a marked-up score's existing listening MIDI.

Grace notes can have an explicit performance in DuET's MIDI, or only a visual
symbol in MusicXML. Preserve both representations. Only an unambiguous, paired
ordinary key press may be changed. Never infer a missing ornament duration.
"""
from collections import Counter, defaultdict, deque
import xml.etree.ElementTree as ET

import mido

from scoreedit import Notation
from .expression import _track
from .strikes import offset,shortened


def write_notation(doc,plan,template,target):
    """Export existing XML when given an empty timing template, without an audition."""
    mid=mido.MidiFile(template)
    if (mid.type!=1 or len(mid.tracks)<2 or len(plan['bars'])!=len(doc.bars)
            or any(msg.type in ('note_on','note_off') for track in mid.tracks for msg in track)):
        raise ValueError('试听 MIDI 与谱面缺少可验证的对应记录。')
    tracks=[[] for _ in mid.tracks]
    end=0
    for rows,track in zip(tracks,mid.tracks):
        t=0
        for j,msg in enumerate(track):
            t+=msg.time
            if msg.type!='end_of_track':rows.append((t,j-len(track),msg))
        end=max(end,t)
    def tick(n,stop):
        release=shortened(n)
        if plan.get('ending') and n.bar==len(doc.bars)-1:
            release=float(n.elem.get('release','0'))
        dt=n.length+release if stop else offset(n.elem)
        q=plan['bars'][n.bar]['q']+(n.start+dt)/doc.contexts[n.bar].divisions
        return round(q*mid.ticks_per_beat)
    count=0
    for n in doc.notes.values():
        if n.rest or n.tied_in:continue
        on,off=tick(n,False),tick(doc._linked(n)[-1],True)
        if not n.length or not 0<=on<off:raise ValueError('谱面含无有效时值的音符。')
        rows=tracks[max(1,min(n.staff,len(tracks)-1))]
        v=max(1,min(127,round(float(n.elem.get('dynamics','71.11'))*.9)))
        rows.append((on,2,mido.Message('note_on',note=n.midi,velocity=v)))
        rows.append((off,1,mido.Message('note_off',note=n.midi,velocity=0)))
        count+=1
    mid.tracks=[_track(rows,end) for rows in tracks]
    mid.save(target)
    return count


class PlaybackEdits:
    @classmethod
    def from_project(cls,folder,plan):
        root=ET.parse(folder/'score.musicxml').getroot()
        return cls(Notation(root),mido.MidiFile(folder/'score.mid'),plan)

    @classmethod
    def for_grace_notes(cls,folder,plan):
        root=ET.parse(folder/'score.musicxml').getroot()
        if root.find('.//grace') is None and root.find('.//glissando') is None:
            return None
        return cls(Notation(root),mido.MidiFile(folder/'score.mid'),plan)

    def __init__(self,score,mid,plan):
        self.midi=mid
        self.rows=[]
        self.stops=[]
        self.mapped={}
        self.count=0
        self.notes={n.uid:n for group in score.by_bar for n in group}
        if mid.type!=1 or len(mid.tracks)<2 or len(score.bars)!=len(plan['bars']):
            raise ValueError('试听 MIDI 与小节结构不一致。')
        slots=defaultdict(list)
        for n in self.notes.values():
            if n.rest or not n.length or n.tied_in:
                continue
            q=plan['bars'][n.bar]['q']+(n.start+offset(n.elem))/score.contexts[n.bar].divisions
            slots[n.staff,round(q*mid.ticks_per_beat),n.midi].append(n.uid)
        pairs=defaultdict(list)
        attacks=Counter()
        for staff,track in enumerate(mid.tracks):
            tick=0
            down=defaultdict(deque)
            rows=[]
            for msg in track:
                tick+=msg.time
                if msg.type=='end_of_track':
                    continue
                idx=len(rows)
                rows.append((tick,idx,msg))
                if msg.type not in ('note_on','note_off'):
                    continue
                keys=down[msg.channel,msg.note]
                if msg.type=='note_on' and msg.velocity:
                    self.count+=1
                    attacks[staff,tick,msg.note]+=1
                    if keys:
                        for item in keys:item[2]=False
                    keys.append([idx,tick,not keys])
                elif keys:
                    on,start,unique=keys.popleft()
                    if unique and tick>start:
                        pairs[staff,start,msg.note].append((staff,on,idx))
            self.rows.append(rows)
            self.stops.append(tick)
        if self.count!=plan['summary']['playback']['attacks']:
            raise ValueError('试听 MIDI 已改变，请重新制谱。')
        # Older exports could be displaced by a complete bar after a pickup.
        # Do not let incidental same-key matches in such bars drive edits.
        starts=[round(b['q']*mid.ticks_per_beat) for b in plan['bars']]
        from bisect import bisect_right
        written=Counter()
        played=Counter()
        for (_,t,k),ids in slots.items():written[t,k]+=len(ids)
        for (_,t,k),count in attacks.items():played[t,k]+=count
        incompatible={bisect_right(starts,t)-1 for t,k in (written-played)|(played-written)}
        unsafe={i for i in incompatible if i<0 or
                (score.bars[i].find('.//grace') is None and score.bars[i].find('.//glissando') is None)}
        for slot,ids in slots.items():
            if self.notes[ids[0]].bar in unsafe:
                continue
            if len(ids)==1 and attacks[slot]==1 and len(pairs[slot])==1:
                self.mapped[ids[0]]=pairs[slot][0]

    def eligible(self,actions):
        result=[]
        for change in actions:
            if change['kind']=='dynamics':
                ids=[uid for uid in change['uids'] if uid in self.mapped]
                if len(ids)>=2:
                    result.append(dict(change,uids=ids))
            elif change['uid'] in self.mapped:
                if change['kind']=='add':
                    anchor=self.notes[self.notes[change['uid']].anchor]
                    if anchor.tied_in or anchor.tied_out or anchor.uid not in self.mapped:
                        continue
                result.append(change)
        return result

    def write(self,doc,actions,target):
        rows=[r.copy() for r in self.rows]
        expected=self.count
        for change in actions:
            op=change['kind']
            for uid in change['uids'] if op=='dynamics' else (change['uid'],):
                if op=='dynamics' and uid not in doc.notes:
                    continue  # A previous accepted trial removed this note.
                if op=='add':
                    uid=self.notes[uid].anchor
                if uid not in self.mapped:
                    raise ValueError('无法唯一核对待调整的 MIDI 按键。')
                staff,on,off=self.mapped[uid]
                track=rows[staff]
                start,order,press=track[on]
                if op=='remove':
                    if uid in doc.notes or press.note!=change['pitch']:
                        raise ValueError('待移除的音符与优化版不一致。')
                    track[on]=track[off]=None
                    expected-=1
                    continue
                n=doc.notes.get(uid)
                if n is None or n.midi!=press.note:
                    raise ValueError('优化版按键与谱面不一致。')
                if op=='add':
                    added=[a for a in doc.groups[n.anchor] if a.uid not in self.notes and a.midi==change['pitch']]
                    if len(added)!=1:
                        raise ValueError('待加入的和弦音不明确。')
                    n=added[0]
                velocity=max(1,min(127,round(float(n.elem.get('dynamics','71.11'))*.9)))
                if op=='dynamics':
                    track[on]=(start,order,press.copy(velocity=velocity))
                elif op=='release':
                    stop,release_order,release=track[off]
                    end=start+round((stop-start)*change['ratio'])
                    if not start<end<stop:raise ValueError('原按键过短，无法调整松键。')
                    track[off]=(end,release_order,release)
                elif op=='add':
                    stop,release_order,release=track[off]
                    track.append((start,order,press.copy(note=n.midi,velocity=velocity)))
                    track.append((stop,release_order,release.copy(note=n.midi)))
                    expected+=1
                else:
                    raise ValueError('不支持的回放调整。')
        result=mido.MidiFile(type=self.midi.type,ticks_per_beat=self.midi.ticks_per_beat)
        result.tracks=[_track([r for r in track if r is not None],end)
                       for track,end in zip(rows,self.stops)]
        result.save(target)
        if sum(m.type=='note_on' and m.velocity>0 for m in mido.MidiFile(target))!=expected:
            raise ValueError('优化版 MIDI 事件数不一致。')
        return expected
