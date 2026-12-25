"""Validate homr's MusicXML and map each event back to its own displayed row."""
from collections import Counter, defaultdict
from copy import deepcopy
import re
import xml.etree.ElementTree as ET

from scoreedit import Notation


def _coordinates(element):
    for child in element:
        if child.tag is ET.Comment:
            found=re.fullmatch(r'\s*imgpos:\s*(-?\d+),\s*(-?\d+)\s*',child.text or '')
            if found:
                x,encoded=map(int,found.groups())
                row,y=divmod(encoded,10000)
                return [row,x,y]


def _align_tie(bar,group,span,expected,div,points,space):
    """Correct an overfull OMR bar only for a visibly aligned, tied anticipation.

    homr sometimes starts a short pickup *on* the beat and inserts the same
    forward in both other voices. Require three independent lanes, the printed
    tie, aligned columns, and an uninterrupted pulse on the opposite staff.
    Never edit a rest, a duration, a pitch or a user-supplied score.
    """
    from scoreedit import scan,UID
    gap=span-expected
    if (space<=0 or gap<=0 or div not in (4*gap,8*gap) or len(bar.findall('backup'))!=2
            or any(e.tag not in ('note','backup','forward','print','barline') for e in bar)
            or any(n.rest or n.tuplet or n.length<=0 or not n.visible for n in group)):
        return
    starts=[n for n in group if n.tied_out]
    ends=[n for n in group if n.tied_in]
    if len(starts)!=1 or len(ends)!=1:return
    a,b=starts[0],ends[0]
    t=a.start
    if (t%div or not 0<t<expected or a.length!=gap or b.start!=t+gap
            or b.length+gap!=div or (a.staff,a.voice,a.midi)!=(b.staff,b.voice,b.midi)):
        return
    lanes=defaultdict(list)
    for n in group:
        if n.uid==n.anchor:lanes[n.staff,n.voice].append(n)
    if len(lanes)!=3 or {s for s,_ in lanes}!={1,2} or sum(s==a.staff for s,_ in lanes)!=2:return
    column=[n for n in group if n.start==b.start and n.uid==n.anchor]
    if len(column)!=3 or any(n.uid not in points for n in [a,*column]):return
    xs=[points[n.uid][1] for n in column]
    if max(xs)-min(xs)>1.25*space or min(xs)-points[a.uid][1]<space:return

    # Work on a copy, preserving the original XML if any cursor check fails.
    trial=deepcopy(bar)
    elements=list(trial)
    index={int(e.get(UID)):i for i,e in enumerate(elements) if e.tag=='note'}
    for (staff,voice),seq in lanes.items():
        lead=(staff,voice)==(a.staff,a.voice)
        first=next((n for n in seq if n.start>=t),None)
        if not first or first.start!=(t if lead else t+gap):return
        if not lead:
            if not any(n.start+n.length==t for n in seq) or seq[-1].start+seq[-1].length!=span:return
            if staff!=a.staff and (seq[0].start or len(seq)<4 or
                    any(n.length!=seq[0].length for n in seq) or sum(n.length for n in seq)!=expected):
                return
        pos=index[first.uid]
        if pos==0 or elements[pos-1].tag!='forward':return
        step=elements[pos-1]
        length=int(step.findtext('duration','0'))
        if length<gap or (not lead and length!=gap):return
        if length==gap:trial.remove(step)
        else:step.find('duration').text=str(length-gap)
    for back in trial.findall('backup'):
        amount=int(back.findtext('duration','0'))
        if amount<=gap:return
        back.find('duration').text=str(amount-gap)
    updated,end=scan(trial,a.bar)
    if end!=expected or any(n.start!=old.start-(gap if old.start>=t else 0)
                            for n,old in zip(updated,group)):return
    for e in trial.findall('note'):e.attrib.pop(UID)
    return trial,updated


def decode(path,rows,title):
    xml=ET.parse(path,parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))).getroot()
    if xml.tag!='score-partwise' or len(xml.findall('part'))!=1:
        raise ValueError('画面未能还原成单乐器钢琴谱。')
    xml.find('work/work-title').text=title
    for name,value in [('part-name','Piano'),('score-instrument/instrument-name','Piano'),
                       ('score-instrument/instrument-sound','keyboard.piano'),('midi-instrument/midi-program','1')]:
        node=xml.find('part-list/score-part/'+name)
        if node is not None:node.text=value
    measures=xml.findall('part/measure')
    if not measures or len(measures)>10000:
        raise ValueError('未读到有效的谱面小节。')
    points={}
    uid=0
    for num,m in enumerate(measures,1):
        m.set('number',str(num))
        for n in m.findall('note'):
            point=_coordinates(n)
            if point and 0<=point[0]<len(rows):
                points[uid]=point
            for comment in list(n):
                if comment.tag is ET.Comment:n.remove(comment)
            uid+=1
    # Notation adds private edit IDs to the tree. Keep exports standards-only.
    score=Notation(deepcopy(xml))
    sections=[i for i,r in enumerate(rows) if not r.get('skip')]
    if not sections:
        raise ValueError('没有可核对的画面谱行。')
    notes=[]
    bars=[]
    q=0.
    section=0
    for i,(m,ctx,group,span) in enumerate(zip(measures,score.contexts,score.by_bar,score.spans)):
        if span<=0 or ctx.divisions<=0:
            raise ValueError(f'画面谱第 {i+1} 小节缺少有效时值。')
        if i and m.find("print[@new-system='yes']") is not None:section+=1
        row_votes=Counter(points[n.uid][0] for n in group if n.uid in points)
        row=row_votes.most_common(1)[0][0] if row_votes else sections[min(section,len(sections)-1)]
        source=rows[row]
        issues=[]
        if source.get('edge'):issues.append('滚动接缝缺少小节线')
        if source.get('weak'):issues.append('谱行结构存疑')
        if len(row_votes)>1:issues.append('跨行小节')
        if not i and not source.get('explicit_meter'):issues.append('起始拍号待核对')
        if source.get('piece') and not source.get('header') and (not i or row!=bars[-1]['row']):
            issues.append('滚动谱段开头未见固定谱号')
        dur=span/ctx.divisions
        beats=ctx.attributes.findtext('time/beats','4')
        unit=ctx.attributes.findtext('time/beat-type','4')
        if beats.isdigit() and unit.isdigit() and int(unit):
            expected=4*int(beats)/int(unit)
            if (dur>expected and expected>0 and (expected*ctx.divisions).is_integer()
                    and 0<i<len(measures)-1 and not issues and len(row_votes)==1
                    and rows[sections[0]].get('explicit_meter') and source['staves']==2):
                target=round(expected*ctx.divisions)
                aligned=_align_tie(score.bars[i],group,span,target,ctx.divisions,
                                   points,source.get('space',0))
                if aligned:
                    fixed,group=aligned
                    m[:]=list(fixed)
                    dur=expected
                    issues.append('已对齐双谱表空隙，请核对延音起点')
            if abs(dur-expected)>.001:
                issues.append('可能为弱起或不完整小节' if i in (0,len(measures)-1) else '小节时值与拍号不符')
        bar=dict(number=i+1,row=row,q=round(q,6),length=round(dur,6),issues=issues,
                 start_s=source['start_s'],end_s=source['end_s'])
        bars.append(bar)
        for n in group:
            if n.rest:continue
            if (n.start<0 or n.length<0 or n.staff not in (1,2) or not 0<=n.midi<=127):
                raise ValueError(f'第 {i+1} 小节的音高、时值或谱表不可读。')
            pos=points.get(n.uid)
            entry=dict(uid=n.uid,bar=i+1,row=row,midi=n.midi,staff=n.staff,voice=n.voice,
                       q=round(q+n.start/ctx.divisions,6),duration=round(n.length/ctx.divisions,6),
                       attack=bool(not n.tied_in and n.length))
            if pos:entry.update(row=pos[0],x=pos[1],y=pos[2])
            notes.append(entry)
        q+=dur
    if not any(n['attack'] for n in notes):
        raise ValueError('画面中没有可读的钢琴音。')
    groups=defaultdict(list)
    for b in bars:groups[b['row']].append(b)
    for j,source in enumerate(rows):
        coverage=groups[j]
        if coverage:
            source['first_bar']=coverage[0]['number']
            source['last_bar']=coverage[-1]['number']
            if source['staves']==2 and len(source['bars'])>len(coverage)+2:
                coverage[0]['issues'].append('可见小节线多于读出的小节')
        else:source.setdefault('skip','此行未形成独立小节')
    return xml,bars,notes
