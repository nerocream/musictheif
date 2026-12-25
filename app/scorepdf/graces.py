"""Keep a printed acciaccatura and verify its existing measured key edges."""
from collections import Counter,defaultdict,deque
from copy import deepcopy
from pathlib import Path
from subprocess import TimeoutExpired
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import mido

from scoreedit import Notation


def _singles(doc):
    for index,group in enumerate(doc.by_bar):
        ctx = doc.contexts[index]
        for j,n in enumerate(group[:-1]):
            if n.length or n.rest or n.elem.find("grace[@slash='yes']") is None:
                continue
            main = group[j+1]
            if (not main.length or main.rest or main.tied_in or n.midi==main.midi
                    or (main.staff,main.voice,main.start)!=(n.staff,n.voice,n.start)
                    or (j>0 and not group[j-1].length and group[j-1].staff==n.staff)):
                continue
            unit = next(rate for tick,_,rate in reversed(ctx.clock) if tick<=n.start)
            start = ctx.seconds+ctx.elapsed(n.start)
            span = ctx.elapsed(n.start+main.length)-ctx.elapsed(n.start)
            if span>.07:
                yield n,start,unit,span


def transfer(root, played, releases, assigned, slope, lag):
    if root.find(".//grace[@slash='yes']") is None:
        return 0
    stops = defaultdict(list)
    for key,a,b in releases:
        stops[key,a].append(b)
    nodes = root.findall('part/measure/note')
    count = 0
    for n,start,unit,span in _singles(Notation(deepcopy(root))):
        if n.uid not in assigned:
            continue
        t,key,_ = played[assigned[n.uid]]
        end = stops.get((key,t),[])
        if len(end)!=1 or key!=n.midi:
            continue
        a,b = (t-lag)/slope-start, (end[0]-lag)/slope-start
        if -.22<=a<=.075 and .015<=b-a<=.24 and b<min(.25,span) and start+a>=0:
            nodes[n.uid].set('attack',str(round(a/unit,5)))
            nodes[n.uid].set('release',str(round(b/unit,5)))
            count+=1
    return count


def _events(path):
    """Reject overlapping repetitions of the same key as alignment anchors."""
    seconds = 0.
    active = defaultdict(deque)
    ambiguous = set()
    events = []
    for msg in mido.MidiFile(path):
        seconds += msg.time
        if msg.type not in ('note_on','note_off'):
            continue
        key = msg.channel,msg.note
        if msg.type=='note_on' and msg.velocity:
            if active[key]:
                ambiguous.add(key)
            active[key].append((seconds,msg.velocity))
        elif active[key]:
            t,vel = active[key].popleft()
            # Keep both edges for the identity check. A negative velocity
            # marks this interval as unavailable for estimating a correction.
            # Moving one event changes floating-point addition order only.
            events.append((key,-vel if key in ambiguous else vel,round(t,6),round(seconds,6)))
            if not active[key]:
                ambiguous.discard(key)
    return [] if any(active.values()) else events


def _controls(path):
    song = mido.MidiFile(path)
    data = [song.ticks_per_beat]
    for index,track in enumerate(song.tracks):
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type in ('control_change','set_tempo','time_signature','key_signature'):
                data.append((index,tick,msg.copy(time=0)))
    return data


def _patch(tree, doc, original):
    changes = []
    staves = tree.findall('Score/Staff')
    for n,at,unit,span in _singles(doc):
        if not {'attack','release'}<=n.elem.attrib.keys() or not 1<=n.staff<=len(staves):
            continue
        bars = staves[n.staff-1].findall('Measure')
        if n.bar>=len(bars):
            continue
        hits = [c for c in bars[n.bar].findall('.//Chord') if c.find('acciaccatura') is not None and
                len(c.findall('Note'))==1 and c.findtext('Note/pitch')==str(n.midi)]
        events = [e for e in original if e[0][1]==n.midi and at-.55<e[2]<=at+.03]
        if len(hits)!=1 or len(events)!=1 or events[0][1]<=0:
            continue
        note = hits[0].find('Note')
        control = note.find('Events/Event')
        if control is None or control.findtext('len')!='0' or len(control)!=1:
            continue
        # MuseScore offsets this pre-beat event by fractions of its main
        # note. Both numbers are deltas to the existing generated event.
        a,b = [at+unit*float(n.elem.get(t)) for t in ('attack','release')]
        key,vel,on,off = events[0]
        delay = round(1000*(a-on)/span)
        adjust = round(1000*((b-a)-(off-on))/span)
        if (not 0<=delay<=2600 or abs(adjust)>2450 or not .015<=b-a<=.24
                or b>at+span or any(e[0]==key and e!=events[0] and e[2]<b and e[3]>a for e in original)):
            continue
        control.insert(0,ET.Element('ontime'))
        control.find('ontime').text = str(delay)
        control.find('len').text = str(adjust)
        changes.append((events[0],(key,vel,a,b)))
    return changes


def calibrate(xml,project,midi,binary,log):
    """Accept only a reopened candidate with identical unaffected MIDI events."""
    from engrave import convert
    root = ET.parse(xml).getroot()
    if root.find(".//note[@attack]/grace[@slash='yes']") is None:
        return 0
    before = _events(midi)
    if not before:
        return 0
    test = Path(project).with_suffix('.grace.mscz')
    probe = test.with_suffix('.mid')
    with ZipFile(project) as src:
        entry = next(name for name in src.namelist() if name.endswith('.mscx'))
        tree = ET.fromstring(src.read(entry))
        changes = _patch(tree,Notation(root),before)
        if not changes:
            return 0
        with ZipFile(test,'x') as target:
            for item in src.infolist():
                data = (ET.tostring(tree,encoding='utf-8',xml_declaration=True)
                        if item.filename==entry else src.read(item))
                target.writestr(item,data)
    try:
        convert(binary,test,probe,log)
        observed = _events(probe)
        if not observed or _controls(midi)!=_controls(probe):
            return 0
    except (ValueError,RuntimeError,OSError,EOFError,IndexError,TimeoutExpired):
        # Only the optional trial failed. Both original files are untouched.
        return 0
    unchanged = Counter(before)
    remaining = Counter(observed)
    for prior,expected in changes:
        unchanged[prior]-=1
        matches = [e for e in remaining if remaining[e] and e[:2]==expected[:2] and
                   abs(e[2]-expected[2])<.009 and abs(e[3]-expected[3])<.009]
        if len(matches)!=1:
            return 0
        remaining[matches[0]]-=1
    if unchanged!=remaining or min(unchanged.values(),default=0)<0:
        return 0
    test.replace(project)
    probe.replace(midi)
    return len(changes)
