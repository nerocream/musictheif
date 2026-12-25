"""Preserve the measured timing of fermatas and rolled chords in MuseScore."""
from collections import defaultdict
from copy import deepcopy
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .strikes import PREFIX,RELEASE,offset,shortened

MEASURED='shipu-measured-'


def marked(root):
    return (any(n.get('id','').startswith(MEASURED) for n in root.iter('fermata')) or
            root.find(".//play/other-play[@type='shipu-measured-glissando']") is not None or
            any(n.get('id','').startswith(RELEASE) for n in root.iterfind('.//note[@release]')) or
            any(n.get('id','').startswith(PREFIX) for n in root.iterfind('.//note[@attack]')))


def _patch_holds(root,staves):
    # Explicit per-beat tempos already contain this extra time. A terminal
    # fermata which belongs to a held last chord is calibrated separately.
    bars=root.findall('part/measure')
    if not staves or any(len(s)!=len(bars) for s in staves):return 0
    count=0
    for i,m in enumerate(bars):
        known=m.findall('.//fermata')
        if not known:continue
        if i==len(bars)-1 and any(n.find('grace') is None and not n.get('id','').startswith(RELEASE)
                                   for n in m.iterfind('.//note[@release]')):continue
        native=[f for staff in staves for f in staff[i].findall('.//Fermata')]
        if len(known)!=len(native):continue
        if not all(f.get('id','').startswith(MEASURED) for f in known):
            # A measured inner hold and a printed terminal fermata can
            # belong to opposite staves. Leave ambiguous mappings alone.
            marks=defaultdict(list)
            for note in m.findall('note'):
                marks[note.findtext('staff','1')].extend(note.findall('notations/fermata'))
            if sum(map(len,marks.values()))!=len(known):continue
            native=[]
            for j,staff in enumerate(staves,1):
                tags=marks[str(j)]
                found=staff[i].findall('.//Fermata')
                if len(tags)==len(found)==1 and tags[0].get('id','').startswith(MEASURED):
                    native.extend(found)
        for f in native:
            value=f.find('timeStretch')
            if value is not None and value.text not in ('2','2.0'):continue
            if value is None:value=ET.SubElement(f,'timeStretch')
            value.text='1'
            count+=1
    return count


def _written_pitches(doc):
    """MusicXML stores sounding pitch, MuseScore stores pitch under the ottava."""
    result={}
    shifts=defaultdict(dict)
    def apply_mark(staff,mark):
        number=mark.get('number','1')
        value={'down':-1,'up':1}.get(mark.get('type'))
        if value:
            shifts[staff][number]=value*{'8':12,'15':24,'22':36}.get(mark.get('size','8'),0)
        elif mark.get('type')=='stop':
            shifts[staff].pop(number,None)
    for bar,group in zip(doc.bars,doc.by_bar):
        cursor=0
        marks=[]
        for node in bar:
            if node.tag in ('note','forward','backup') and node.find('chord') is None:
                cursor+=int(node.findtext('duration','0'))*(-1 if node.tag=='backup' else 1)
            for mark in node.iterfind('direction-type/octave-shift'):
                t=cursor+float(node.findtext('offset','0'))
                marks.append((t,int(node.findtext('staff','1')),mark))
        marks.sort(key=lambda row:row[0])
        j=0
        for n in sorted(group,key=lambda n:n.start):
            while j<len(marks) and marks[j][0]<=n.start:
                _,staff,mark=marks[j]
                apply_mark(staff,mark)
                j+=1
            if not n.rest:result[n.uid]=n.midi+sum(shifts[n.staff].values())
        for _,staff,mark in marks[j:]:apply_mark(staff,mark)
    return result


def _gliss(chord,group,staff,written):
    from glissando import embedded
    a=chord[0]
    mark=a.elem.find("notations/glissando[@type='start']")
    if mark is None or a.tied_in or a.tied_out:return False
    dest=[n for n in group if n.midi is not None and n.start==a.start+a.length
          and n.staff==a.staff and n.voice==a.voice and
          any(m.get('number','1')==mark.get('number','1')
              for m in n.elem.findall("notations/glissando[@type='stop']"))]
    if len(dest)!=1:return False
    route=embedded(a.elem,a.midi,dest[0].midi)
    if not route:return False
    hits=[c.find('Note') for c in staff.findall('.//Chord') if len(c.findall('Note'))==1
          and c.find('.//Glissando') is not None and c.findtext('Note/pitch')==str(written[a.uid])]
    if len(hits)!=1 or hits[0].find('Events') is not None:return False
    ticks=[round(t*1000) for t,k,v in route]
    if any(b<=a for a,b in zip(ticks,ticks[1:])):return False
    events=ET.SubElement(hits[0],'Events')
    for (_,key,_),start,end in zip(route,ticks,ticks[1:]):
        node=ET.SubElement(events,'Event')
        ET.SubElement(node,'pitch').text=str(key-a.midi)
        ET.SubElement(node,'ontime').text=str(start)
        ET.SubElement(node,'len').text=str(end-start)
    return True


def _reattack(doc,grace,chord,staff,target,written):
    """Translate a measured acciaccatura across a possible change of tempo."""
    from .reattack import PREFIX as REATTACK
    if (not grace.elem.get('id','').startswith(REATTACK)
            or grace.elem.find("grace[@slash='yes']") is None
            or grace.elem.findtext('type')!='eighth' or grace.length
            or grace.midi not in {n.midi for n in chord}):return
    head=chord[0]
    if (grace.staff,grace.voice,grace.start)!=(head.staff,head.voice,head.start):return
    # Only the single app-created grace directly preceding this chord in
    # the same voice may have its imported, default zero event adjusted.
    pairs=[a for v in staff.findall('voice') for a,b in zip(v,v[1:]) if b is target]
    if len(pairs)!=1:return
    g=pairs[0]
    if (g.tag!='Chord' or g.find('acciaccatura') is None or g.findtext('durationType')!='eighth'
            or len(g.findall('Note'))!=1 or g.findtext('Note/pitch')!=str(written[grace.uid])):return
    note=g.find('Note')
    events=note.find('Events')
    if events is not None and (len(events)!=1 or events.findtext('Event/len')!='0'
                               or events.findtext('Event/ontime','0')!='0'):return
    ctx=doc.contexts[head.bar]
    rate=next(pt[2] for pt in reversed(ctx.clock) if pt[0]<=head.start)
    try:
        a,b=(float(grace.elem.get(k,''))*rate for k in ('attack','release'))
    except ValueError:return
    if not (-.20<=a<0 and .02<=b-a<=.2):return
    def position(delta):
        seconds=ctx.elapsed(head.start)+delta
        tick,at,step=next((pt for pt in reversed(ctx.clock) if pt[1]<=seconds),ctx.clock[0])
        return tick+(seconds-at)/step-head.start
    # MuseScore's grace event starts one written eighth before the beat,
    # but is expressed in thousandths of the following chord's length.
    start,end=position(a),position(b)
    on=round(1000*(ctx.divisions/2+start)/head.length)
    length=round(1000*(end-start)/head.length)
    if not (0<on<1000 and length>0 and head.start+start>=0):return
    if events is None:events=ET.SubElement(note,'Events')
    else:events.clear()
    event=ET.SubElement(events,'Event')
    ET.SubElement(event,'ontime').text=str(on)
    ET.SubElement(event,'len').text=str(length)


def _patch_chords(root,staves):
    if (root.find('.//note[@attack]') is None and root.find('.//note[@release]') is None
            and root.find('.//glissando') is None):return 0
    from scoreedit import Notation
    doc=Notation(deepcopy(root))
    written=_written_pitches(doc)
    changes=0
    if any(len(s)!=len(doc.bars) for s in staves):return 0
    for i,group in enumerate(doc.by_bar):
        chords=defaultdict(list)
        graces={n.uid+1:n for n in group if not n.rest and n.elem.find('grace') is not None}
        for n in group:
            if not n.rest:chords[n.anchor].append(n)
        for chord in chords.values():
            staff=chord[0].staff
            if not 1<=staff<=len(staves):continue
            if len(chord)==1:
                if chord[0].elem.find('play') is not None:
                    changes+=int(_gliss(chord,group,staves[staff-1][i],written))
                n=chord[0]
                dt=shortened(n)
                if dt:
                    hits=[c.find('Note') for c in staves[staff-1][i].findall('.//Chord')
                          if len(c.findall('Note'))==1 and c.findtext('Note/pitch')==str(written[n.uid])]
                    if len(hits)!=1 or hits[0].find('Events') is not None:continue
                    event=ET.SubElement(ET.SubElement(hits[0],'Events'),'Event')
                    ET.SubElement(event,'len').text=str(round(1000*(1+dt/n.length)))
                    changes+=1
                continue
            if len(chord)>8 or not all(n.elem.get('id','').startswith(PREFIX)
                    and n.length>0 and not n.tied_in for n in chord):continue
            pitches=sorted(written[n.uid] for n in chord)
            if len(set(pitches))!=len(chord):continue
            hits=[c for c in staves[staff-1][i].findall('.//Chord')
                  if sorted(int(n.findtext('pitch','-1')) for n in c.findall('Note'))==pitches]
            if len(hits)!=1 or hits[0].find('.//Events') is not None:continue
            original={written[n.uid]:n for n in chord}
            edits=[]
            for note in hits[0].findall('Note'):
                n=original[int(note.findtext('pitch'))]
                delay=round(offset(n.elem)*1000/n.length)
                if not -950<=delay<=820:break
                edits.append((note,n,delay))
            if len(edits)!=len(chord):continue
            prior=graces.get(chord[0].uid)
            if prior:
                _reattack(doc,prior,chord,staves[staff-1][i],hits[0],written)
            for note,n,delay in edits:
                event=ET.SubElement(ET.SubElement(note,'Events'),'Event')
                ET.SubElement(event,'ontime').text=str(delay)
                ET.SubElement(event,'len').text=str(1000-delay)
                changes+=1
    return changes


def write_timing(root,project):
    """Only translate our own MusicXML timing metadata, leaving print layout intact."""
    if not marked(root) or len(root.findall("part"))!=1:return
    new=project.with_suffix(".timed")
    with ZipFile(project) as src:
        parts=[k for k in src.namelist() if k.endswith('.mscx')]
        if len(parts)!=1:return
        tree=ET.fromstring(src.read(parts[0]))
        staves=[s.findall('Measure') for s in tree.findall('Score/Staff')]
        holds=_patch_holds(root,staves)
        keys=_patch_chords(root,staves)
        if not holds and not keys:return
        raw=ET.tostring(tree,encoding='utf-8',xml_declaration=True)
        with ZipFile(new,'x') as out:
            for item in src.infolist():
                out.writestr(item,raw if item.filename==parts[0] else src.read(item))
    new.replace(project)
    return True
