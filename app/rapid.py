"""Preserve the performed ordering of written-out piano trills and tremolos.

Only existing attacks can move. Bound both ends in score time and never carry
a correction across a barline, a rest, a held chord, or an edited measure.
"""
from collections import defaultdict
from itertools import groupby
import json
from math import isfinite
from pathlib import Path
from statistics import median
import xml.etree.ElementTree as ET


def _same_layout(path,score):
    """A finger-only edition may add labels but must retain every written event."""
    from scoreedit import Notation
    original=Notation(ET.parse(path).getroot())
    def identity(doc):
        return [(n.bar,n.start,n.length,n.staff,n.voice,n.midi,n.tied_in,n.tied_out)
                for notes in doc.by_bar for n in notes]
    return original.spans==score.spans and identity(original)==identity(score)


def _recording(xml, score):
    if not xml:
        return {}, []
    from engine import checked
    from glissando import _attacks
    path = Path(xml)
    base = path.parent
    mapping = None
    ignored = {}
    fingers = path.name in ('fingering_draft.musicxml','fingering.musicxml')
    if path.name=='fingering.musicxml' and base.parent.name=='confirmed':
        base = base.parent.parent
    elif path.name=='score.musicxml' and (base.name=='feedback' or base.parent.name=='revisions'):
        report = json.loads((base/'result.json').read_text('utf8'))
        if base.name=='feedback' and report.get('status')!='improved':
            return {}, []
        checked(path,report['sha256'])
        mapping = report['note_ids']
        if len(mapping)!=sum(map(len,score.by_bar)) or len(set(mapping))!=len(mapping):
            return {}, []
        if base.parent.name=='revisions':
            ignored=json.loads((base/'edits.json').read_text('utf8'))['measures']
            base=base.parent.parent
        else:
            base=base.parent
    elif path.name!='score.musicxml' and not fingers:
        return {}, []
    work = base/'analysis'
    if not (work/'articulation.json').is_file():
        return {}, []
    info = json.loads((work/'musical.json').read_text('utf8'))
    checked(base/'score.musicxml',info['xml_sha256'])
    if fingers and not _same_layout(base/'score.musicxml',score):
        return {}, []
    if mapping is not None and report['base_xml']!=info['xml_sha256']:
        return {}, []
    if getattr(score,'digest',info['xml_sha256'])!=info['xml_sha256']:
        return {}, []
    # Recheck even on a cache hit. A user can replace a performance mid-session.
    attacks = _attacks(base/'performance.mid',info['midi_sha256'])
    rows = json.loads((work/'articulation.json').read_text('utf8'))
    measured, unused = {}, []
    seen = set()
    for row in rows:
        i = row['input_id']
        if type(i)!=int or not 0<=i<len(attacks):
            continue
        if i in seen:
            return {}, []
        seen.add(i)
        at,p,v = attacks[i]
        if not (p==row['midi'] and v==row['velocity'] and abs(at-row['onset_s'])<.0005):
            continue
        # Analysis JSON rounds to microseconds. Retain the MIDI attack itself
        # so existing rapid passages keep their sample timing.
        row['onset_s'] = at
        uid = row.get('xml_index')
        if uid is None:
            unused.append(row)
        elif uid in measured:
            return {}, []
        else:
            measured[uid] = row
    result = {}
    edits = getattr(score,'state',{}).get('measures',{})
    for bar,items in enumerate(score.by_bar):
        if str(bar) in ignored or str(bar) in edits:
            continue
        for n in items:
            original = n.uid if mapping is None else mapping[n.uid]
            found = measured.get(original)
            if found and found['midi']==n.midi:
                result[n.uid] = found
    return result, unused


def recording(xml,score):
    """Check the edition and recording once for both rapid passages and graces."""
    try:
        return _recording(xml,score)
    except (OSError,ValueError,TypeError,IndexError,KeyError,ImportError,EOFError,AttributeError,
            OverflowError,ET.ParseError):
        return {}, []


def _reference(xml,score):
    rows,_ = recording(xml,score)
    return {uid:r['onset_s'] for uid,r in rows.items()}


def _streams(voice, measured):
    """An ordinary chord breaks a run. Retain two staggered attacks provisionally."""
    pending = []
    for _,items in groupby(voice,key=lambda n:n.start):
        group = list(items)
        if len(group)==2 and all(n.uid in measured for n in group):
            group.sort(key=lambda n:measured[n.uid])
            gap=measured[group[1].uid]-measured[group[0].uid]
            if .020<=gap<=.105 and group[1].midi!=group[0].midi:
                pending.extend(group)
                continue
        if len(group)==1:
            pending.append(group[0])
        else:
            yield pending
            pending = []
    yield pending


def _runs(notes, starts, measured):
    i = 0
    while i+4<len(notes):
        a,b = notes[i:i+2]
        pair = a.midi,b.midi
        j = i+1
        while j<len(notes):
            prev,n = notes[j-1],notes[j]
            if (n.midi not in pair or n.start not in (prev.start,prev.start+prev.length)
                    or starts[n.uid]-starts[prev.uid]>.175):
                break
            j+=1
        if pair[0]!=pair[1]:
            # A recorded two-key roll can restart on the same key. Keep the
            # original order (including those repeats), never add a missing hit.
            repeats=[k for k in range(i+1,j) if notes[k].midi==notes[k-1].midi]
            if repeats and (j-i<8 or len(repeats)*5>j-i-1
                            or not all(n.uid in measured for n in notes[i:j])):
                j=repeats[0]
        # Do not take just one member of a simultaneous group at either end.
        if j<len(notes) and notes[j-1].start==notes[j].start:
            j-=1
        if j-i>=5 and not (i and a.start==notes[i-1].start):
            segment = notes[i:j]
            gaps = [starts[y.uid]-starts[x.uid] for x,y in zip(segment,segment[1:])]
            limit = .146 if abs(a.midi-b.midi)<=2 else .100
            # A series of rolled dyads is still a series of chords. Require
            # isolated stacks among otherwise separate written attacks.
            if (.018<=median(gaps)<=limit and (len(segment)>=6 or 0 not in gaps)
                    and gaps.count(0)*4<=len(gaps)
                    and not any(x==y==0 for x,y in zip(gaps,gaps[1:]))):
                yield segment
                i=j
                continue
        i+=1


def _positions(run, starts, measured):
    grid = [starts[n.uid] for n in run]
    if not all(n.uid in measured for n in run):
        return grid
    hits = [measured[n.uid] for n in run]
    if not all(.018<=b-a<=.18 for a,b in zip(hits,hits[1:])):
        return grid
    span = grid[-1]-grid[0]
    scale = span/(hits[-1]-hits[0])
    if not .72<=scale<=1.32:
        return grid
    fitted = [round(grid[0]+(s-hits[0])*scale,7) for s in hits]
    error = max(abs(a-b) for a,b in zip(grid,fitted))
    if error>.110 or error<.009:
        return grid
    return fitted


def shape(score, xml, tones, starts, reserved, recording_rows=None):
    candidates = []
    edited = getattr(score,'state',{}).get('measures',{})
    for bar,items in enumerate(score.by_bar):
        if str(bar) in edited:
            continue
        voices = defaultdict(list)
        for n in items:
            if (n.uid not in tones or n.uid in reserved or n.tied_in or n.tied_out
                    or not n.length or not n.visible or n.elem.find('notations/glissando') is not None):
                continue
            voices[n.staff,n.voice].append(n)
        for group in voices.values():
            if len(group)<5:
                continue
            group.sort(key=lambda n:n.start)
            if any(starts[d.uid]-starts[a.uid]<=.59 and len({a.midi,b.midi,c.midi,d.midi})<=2
                   for a,b,c,d in zip(group,group[1:],group[2:],group[3:])):
                candidates.append(group)
    if not candidates:
        return {}
    measured = (_reference(xml,score) if recording_rows is None else
                {uid:r['onset_s'] for uid,r in recording_rows.items()})
    changed = {}
    for voice in candidates:
        for stream in _streams(voice,measured):
            for run in _runs(stream,starts,measured):
                times = _positions(run,starts,measured)
                if any(not isfinite(t) or t-a<.014 for a,t in zip(times,times[1:])):
                    continue
                for n,t,after in zip(run,times,times[1:]):
                    tone = tones[n.uid]
                    # Keep already detached notes short. For overlapping key
                    # presses, lift just before the next attack in this voice.
                    interval = after-t
                    gap = min(.014,interval*(.13 if run[0].midi==run[1].midi else .085))
                    end = round(min(t+tone[1]-tone[0],after-gap),7)
                    if end>t and (t!=tone[0] or end!=tone[1]):
                        tone[:2] = t,end
                        changed[n.uid] = tuple(tone)
    return changed
