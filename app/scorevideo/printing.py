"""A checked MuseScore import copy for damaged digital-score recognition.

Never edit the recognized MusicXML or its note IDs. These are serialization
repairs for homr input only. A saved project must reopen with the original
measure lengths, pitched events and written grace positions.
"""
from collections import Counter, defaultdict
from fractions import Fraction
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from scoreedit import Notation, UID


def _duration(parent,ticks):
    ET.SubElement(parent,'duration').text=str(ticks)
    return parent


def _hidden(staff,voice,ticks,*,whole=False):
    note=ET.Element('note',{'print-object':'no'})
    ET.SubElement(note,'rest',**({'measure':'yes'} if whole else {}))
    _duration(note,ticks)
    ET.SubElement(note,'voice').text=str(voice)
    if not whole:
        ET.SubElement(note,'type').text='16th'
        mod=ET.SubElement(note,'time-modification')
        ET.SubElement(mod,'actual-notes').text='3'
        ET.SubElement(mod,'normal-notes').text='2'
    ET.SubElement(note,'staff').text=str(staff)
    return note


def _broken(notes,unit):
    """Broken 3:2 runs, including a closed bracket missing its last rest."""
    opened=False
    end=None
    start=None
    for n in notes:
        if opened and (n.start!=end or not n.tuplet):
            return True
        if not n.tuplet:
            continue
        begin=n.elem.find("notations/tuplet[@type='start']") is not None
        close=n.elem.find("notations/tuplet[@type='stop']") is not None
        if begin and close:
            return True
        if begin:
            start=n.start
        # A complete 3:2 group can include 32nds or dots. Its reduced
        # duration in quarters has no factor of three in the denominator.
        if close and opened and Fraction(n.start+n.length-start,6*unit).denominator%3==0:
            return True
        opened=(opened or begin) and not close
        end=n.start+n.length
    return opened


def _triplets(run,left,right,groups,unit,width):
    """Complete the bracket in the existing gaps. No pitched note can move."""
    staff=run[0].staff
    voice=run[0].elem.findtext('voice')
    anchors={n.start:n for n in run}
    if (right-left)%width:
        raise ValueError('连音组边界不明确。')
    t=left
    while t<right:
        n=anchors.get(t)
        items=groups[n.uid] if n else [_hidden(staff,voice,unit)]
        length=n.length if n else unit
        phase=(t-left)%width
        if phase+length>width:
            raise ValueError('连音组时值超出边界。')
        for i,e in enumerate(items):
            marks=e.find('notations')
            if marks is not None:
                for tag in marks.findall('tuplet'):marks.remove(tag)
            if i==0 and (phase==0 or phase+length==width):
                if marks is None:marks=ET.SubElement(e,'notations')
                ET.SubElement(marks,'tuplet',type='start' if phase==0 else 'stop',number='1')
            yield e
        t+=length


def _complete(run,unit):
    """Cover whole triplet groups without putting a bracket through a note."""
    a=run[0].start
    z=run[-1].start+run[-1].length
    start=a//(3*unit)*(3*unit)
    for width in (3*unit,6*unit,12*unit):
        if all((n.start-start)%width+n.length<=width for n in run):
            return start,start+((z-start+width-1)//width)*width,width
    raise ValueError('无法确定连音组的完整边界。')


def _lane(notes,groups,unit,span,extra,first_voice):
    # Place the shortest complete group in the available silence. Anchors
    # and the end of the measure bound the search in both directions.
    blocks=[]
    for n in notes:
        if n.rest:continue
        if (n.tuplet and blocks and blocks[-1][-1].tuplet
                and n.start==blocks[-1][-1].start+blocks[-1][-1].length):
            blocks[-1].append(n)
        else:
            blocks.append([n])
    out=[]
    cursor=0
    mixed=any(n.tuplet and n.length==2*unit for n in notes)
    for i,run in enumerate(blocks):
        start=run[0].start
        stop=run[-1].start+run[-1].length
        separate=False
        if run[0].tuplet:
            if any(n.length not in (unit,2*unit,4*unit) or n.start%unit for n in run):
                raise ValueError('无法精确表示连音组。')
            if mixed:
                left,right,width=_complete(run,unit)
                limit=blocks[i+1][0].start if i+1<len(blocks) else span
                if left>=cursor and right<=limit:
                    start,stop=left,right
                else:
                    # Only the added silence would overlap an adjacent attack.
                    # Use a spare voice on the same staff, then reset its cursor.
                    if right>span:
                        raise ValueError('连音组越过小节末尾。')
                    voice=first_voice+len(extra)
                    branch=[_duration(ET.Element('forward'),left)] if left else []
                    for e in _triplets(run,left,right,groups,unit,width):
                        if e.find('voice') is None:
                            raise ValueError('画面谱缺少连音组声部。')
                        e.find('voice').text=str(voice)
                        branch.append(e)
                    branch.append(_duration(ET.Element('backup'),right))
                    extra.append(branch)
                    separate=True
            else:
                stride=3*unit
                width=stride if all(n.length==unit for n in run) else 2*stride
                size=((stop-start+stride-1)//stride)*stride
                start=max(cursor,stop-size)
                stop=start+size
        if start<cursor or start>run[0].start or stop>span:
            raise ValueError('连音组之间没有可用空隙。')
        for rest in notes:
            if rest.rest and not rest.tuplet and cursor<=rest.start and rest.start+rest.length<=start:
                if cursor<rest.start:out.append(_duration(ET.Element('forward'),rest.start-cursor))
                out.extend(groups[rest.uid])
                cursor=rest.start+rest.length
        if cursor<start:out.append(_duration(ET.Element('forward'),start-cursor))
        if separate:
            out.append(_duration(ET.Element('forward'),stop-start))
        elif run[0].tuplet:
            out.extend(_triplets(run,start,stop,groups,unit,width))
        else:
            out.extend(groups[run[0].uid])
        cursor=stop
    return out,cursor


def _broken_lanes(notes,unit):
    lanes=defaultdict(list)
    for n in notes:
        if n.uid==n.anchor:lanes[n.staff,n.voice].append(n)
    for lane in lanes.values():
        if all(not n.tuplet or (n.elem.findtext('time-modification/actual-notes'),
                n.elem.findtext('time-modification/normal-notes'))==('3','2') for n in lane):
            if _broken(lane,unit):
                yield lane


def _brackets(measure,notes,div,span,broken):
    """Repair only independent homr lanes separated by full cursor resets."""
    groups=defaultdict(list)
    for n in notes:
        groups[n.anchor].append(n.elem)
    items=list(measure)
    index={elem:i for i,elem in enumerate(items)}
    replacements=[]
    extra=[]
    first_voice=max(int(n.voice) for n in notes)+1
    for lane in broken:
        if any(n.length<=0 for n in lane):
            raise ValueError('连音组包含装饰音，未自动调整。')
        start=index[lane[0].elem]
        while start and items[start-1].tag=='forward':start-=1
        stop=index[groups[lane[-1].uid][-1]]+1
        if (any(e.tag not in ('note','forward') for e in items[start:stop])
                or [e for e in items[start:stop] if e.tag=='note']!=[e for n in lane for e in groups[n.uid]]):
            raise ValueError('连音组与其他声部交叠。')
        output,end=_lane(lane,groups,div//6,span,extra,first_voice)
        if stop<len(items) and items[stop].tag=='backup':
            amount=items[stop].find('duration')
            if int(amount.text)!=lane[-1].start+lane[-1].length:
                raise ValueError('连音组后的声部起点不明确。')
            amount.text=str(end)
        replacements.append((start,stop,output))
    for start,stop,output in sorted(replacements,reverse=True):
        measure[start:stop]=output
    if extra:
        index=next(i for i,e in enumerate(measure) if e.tag in ('note','forward'))
        measure[index:index]=[e for branch in extra for e in branch]


def _grace_ends(measure):
    # A grace chord between the end of a note and a forward belongs at
    # that exact cursor. Default attachment would move it across the gap.
    previous=None
    pending=[]
    for e in measure:
        if e.tag=='note':
            grace=e.find('grace')
            if grace is not None:
                if previous is not None and previous.find('pitch') is not None and all(
                        e.findtext(k,'1')==previous.findtext(k,'1') for k in ('voice','staff')):
                    pending.append(grace)
            else:
                pending=[]
                previous=e
        elif e.tag in ('backup','forward'):
            if e.tag=='forward' and int(e.findtext('duration','0'))>0:
                for grace in pending:
                    if not grace.attrib:grace.set('steal-time-previous','0')
            pending=[]
            previous=None


def _events(score):
    result=[]
    for ctx,span,notes in zip(score.contexts,score.spans,score.by_bar):
        d=ctx.divisions
        result.append((Fraction(span,d),Counter(
            (n.staff,n.midi,Fraction(n.start,d),Fraction(n.length,d))
            for n in notes if not n.rest)))
    return result


def _voice_collision(notes):
    used={}
    for n in notes:
        if n.anchor==n.uid and n.length and not n.rest:
            other=used.setdefault((n.start,n.voice),n.staff)
            if n.staff!=other:return True
    return False


def _lanes(notes,reserve):
    # homr can reuse one voice ID for simultaneous, independent anchors on
    # the two staves. MuseScore treats them as one cross-staff voice.
    staff_voices=defaultdict(set)
    for n in notes:staff_voices[n.staff].add(int(n.voice))
    ids={}
    for staff,voices in staff_voices.items():
        if staff not in (1,2) or len(voices)+reserve>4:
            raise ValueError('无法无损分配画面谱声部。')
        for i,voice in enumerate(sorted(voices)):
            ids[staff,voice]=4*(staff-1)+1+i+reserve
    for n in notes:
        elem=n.elem.find('voice')
        if elem is None:
            raise ValueError('画面谱缺少声部编号。')
        elem.text=str(ids[n.staff,int(n.voice)])


def prepare(root,work):
    """Return the private import copy, expected timeline and padded bars, if needed."""
    score=Notation(root)
    collisions={i for i,notes in enumerate(score.by_bar) if _voice_collision(notes)}
    irregular={}
    for i,(notes,ctx) in enumerate(zip(score.by_bar,score.contexts)):
        if ctx.divisions<=0 or ctx.divisions%6 or not any(n.tuplet for n in notes):
            continue
        broken=list(_broken_lanes(notes,ctx.divisions//6))
        if broken:
            irregular[i]=broken
    if not (collisions or irregular):
        return None
    expected=_events(score)
    padded={}
    for i,(m,notes,ctx,span) in enumerate(zip(score.bars,score.by_bar,score.contexts,score.spans)):
        if i in irregular:
            _brackets(m,notes,ctx.divisions,span,irregular[i])
            # Use a hidden full-measure first voice on the import grid only.
            # The generated project is reset to the exact rational length.
            step=ctx.divisions//2
            padded_ticks=((span+step-1)//step)*step
            if padded_ticks!=span:
                padded[i]=(Fraction(span,4*ctx.divisions),Fraction(padded_ticks,4*ctx.divisions))
        _grace_ends(m)
    # Re-scan after adding internal rests. This also validates the cursor
    # resets before the temporary file is ever passed to MuseScore.
    imported=Notation(root)
    if _events(imported)!=expected:
        raise ValueError('画面谱转换前的音符或小节位置不一致。')
    for i,(m,notes,ctx) in enumerate(zip(imported.bars,imported.by_bar,imported.contexts)):
        if collisions or i in irregular:
            _lanes(notes,int(i in padded))
        if i in padded:
            duration=int(padded[i][1]*4*ctx.divisions)
            pos=next(j for j,e in enumerate(m) if e.tag in ('note','forward'))
            for staff in sorted({n.staff for n in notes}):
                m.insert(pos,_hidden(staff,4*staff-3,duration,whole=True))
                m.insert(pos+1,_duration(ET.Element('backup'),duration))
                pos+=2
    for n in root.iter('note'):n.attrib.pop(UID,None)
    path=work/'import.musicxml'
    ET.ElementTree(root).write(path,encoding='utf-8',xml_declaration=True)
    return path,expected,padded,sorted(collisions|irregular.keys())


def _restore_lengths(project,padded):
    """Adjust only generated full-measure placeholders, never played notes."""
    if not padded:return
    tmp=project.with_suffix('.tmp')
    seen=False
    with ZipFile(project) as src,ZipFile(tmp,'w') as dest:
        for info in src.infolist():
            data=src.read(info)
            if info.filename.endswith('.mscx'):
                root=ET.fromstring(data)
                for staff in root.findall('./Score/Staff'):
                    measures=staff.findall('Measure')
                    for i,(exact,grid) in padded.items():
                        if i>=len(measures):
                            raise ValueError('转换后的画面谱缺少小节。')
                        m=measures[i]
                        rest=m.find('voice/Rest')
                        if (Fraction(m.get('len','0'))!=grid or rest is None
                                or rest.findtext('durationType')!='measure'
                                or Fraction(rest.findtext('duration','0'))!=grid):
                            raise ValueError('无法核对画面谱临时计时声部。')
                        m.set('len',str(exact))
                        rest.find('duration').text=str(exact)
                        seen=True
                data=ET.tostring(root,encoding='utf-8',xml_declaration=True)
            dest.writestr(info,data)
    if not seen:raise ValueError('未找到画面谱临时计时声部。')
    tmp.replace(project)


def export(prepared,binary,project,pdf,midi,log):
    from engrave import convert
    path,expected,padded,changed=prepared
    convert(binary,path,project,log)
    _restore_lengths(project,padded)
    check=path.with_name('roundtrip.musicxml')
    convert(binary,project,check,log)
    actual=_events(Notation(ET.parse(check).getroot()))
    if len(actual)!=len(expected):
        raise ValueError('重新打开工程后画面谱小节数变化。')
    for i,(a,b) in enumerate(zip(expected,actual),1):
        if a!=b:
            raise ValueError(f'重新打开工程后第 {i} 小节的音符、位置或时值变化，已保留识别原稿。')
    convert(binary,project,pdf,log)
    if midi:convert(binary,project,midi,log)
    return [i+1 for i in changed]
