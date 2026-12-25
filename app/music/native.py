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
        if not known or not all(f.get('id','').startswith(MEASURED) for f in known):continue
        if i==len(bars)-1 and any(not n.get('id','').startswith(RELEASE)
                                   for n in m.iterfind('.//note[@release]')):continue
        native=[f for staff in staves for f in staff[i].findall('.//Fermata')]
        if len(known)!=len(native):continue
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
