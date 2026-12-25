"""Identify a repeated key collapsed into a single slot. Work from fixed observation IDs only."""
from bisect import bisect_left
from collections import defaultdict
from copy import deepcopy
from io import BytesIO
import xml.etree.ElementTree as ET

PREFIX='shipu-reattack-'


def find_repeats(score,clock,rows,audio):
    """Require identical DuET decisions and two separate, confirmed key presses."""
    if (clock.method=='midi' or len(rows)!=len(score.audio) or
            len(score.by_id)==len(score.audio) or score.tree.find('.//grace') is not None):
        return
    by_slot=defaultdict(list)
    confirmed=defaultdict(list)
    by_key=defaultdict(list)
    chords=defaultdict(list)
    for row,n in zip(rows,score.audio):
        code=row.get('row',[])
        if row.get('input_id')!=n['input_id'] or row.get('pitch')!=n['midi'] or len(code)!=11:
            return
        by_key[n['midi']].append(n)
        if not code[-1]:
            by_slot[n['midi'],row['bar'],tuple(code)].append(n)
    for r in audio.get('notes',[]):
        if (r.get('primary') and r.get('second') and r.get('supported')
                and r.get('issue') is None and abs(r['second_onset']-r['onset_s'])<=.012):
            confirmed[r['midi']].append(r['onset_s'])
    for n in score.attacks:
        chords[n.staff,n.voice,n.quarter].append(n)
    def verified(event):
        times=confirmed[event['midi']]
        t=event['onset_s']
        k=bisect_left(times,t-.001)
        return k<len(times) and abs(times[k]-t)<=.001
    for events in by_slot.values():
        if len(events)!=2 or sum(e['input_id']in score.by_id for e in events)!=1:
            continue
        a,b=sorted(events,key=lambda e:e['onset_s'])
        head=score.by_id.get(a['input_id']) or score.by_id[b['input_id']]
        t,z=a['onset_s'],b['onset_s']
        beat=float(clock.time(head.quarter))
        if not (.060<=z-t<=.17 and .025<=a['offset_s']-t and .003<=z-a['offset_s']<=.055
                and b['offset_s']-z>=.135 and .02<=beat-t<=.185 and -.02<=z-beat<=.09
                and max(head.bar.start,head.quarter-.46)<=clock.quarter(t)<head.quarter
                and verified(a) and verified(b)):
            continue
        if any(e is not a and e is not b and (t-.21<e['onset_s']<z+.21 or e['onset_s']<t<e['offset_s'])
               for e in by_key[head.pitch]):
            continue
        chord=chords[head.staff,head.voice,head.quarter]
        if not 2<=len(chord)<=5 or len({n.pitch for n in chord})!=len(chord):
            continue
        if any(n.uid is None or n.length!=head.length or n.length<.5
               or n.element.find('time-modification') is not None
               or n.element.find('tie') is not None or n.element.find('notations') is not None
               or any(k in n.element.attrib for k in ('id','attack','release')) for n in chord):
            continue
        later={}
        for n in chord:
            event=b if n is head else n.event
            when=event['onset_s']
            delta=float(clock.quarter(when))-n.quarter
            if (not verified(event) or abs(when-z)>.05 or abs(delta)>.25*min(1.,n.length)
                    or when<clock.seconds[0] or event['offset_s']-when<.06
                    or any(p is not n and p.pitch==n.pitch and
                           (p.bar is n.bar or p.quarter<n.quarter and p.quarter+p.length>n.quarter+delta+1e-6)
                           for p in score.attacks)):
                break
            later[event['input_id']]=round(delta*n.bar.divisions,6)
        else:
            yield head,a,b,min(n.index for n in chord),later


def restore(score,clock,pieces,rows,audio):
    """Reattach the later played key to its chord and preserve the earlier as a grace.

    Do not touch the source layout or performance. Only an isolated precursor
    that was released before the main chord can take this path. Every existing
    staff, voice, onset and written length has to survive the XML round trip.
    """
    from .timeline import Timeline
    matches=list(find_repeats(score,clock,rows,audio))
    if not matches:return
    root=deepcopy(score.tree.getroot())
    nodes=root.findall('part/measure/note')
    parent={n:m for m in root.findall('part/measure')for n in m.findall('note')}
    changes={};shifts={};graces={}
    for n,a,b,index,timing in matches:
        if any(k in shifts for k in timing):return
        owner=nodes[index]
        if owner.find('chord')is not None:return
        bar=parent[owner]
        pos=float(clock.time(n.quarter))
        scale=n.bar.divisions*float(clock.tempo(n.quarter))/60.
        grace=ET.Element('note',id=PREFIX+str(a['input_id']),dynamics=str(round(a['velocity']*100/90,2)),
                attack=str(round((a['onset_s']-pos)*scale,6)),release=str(round((a['offset_s']-pos)*scale,6)))
        ET.SubElement(grace,'grace',slash='yes')
        grace.append(deepcopy(nodes[n.index].find('pitch')))
        ET.SubElement(grace,'voice').text=n.voice
        ET.SubElement(grace,'type').text='eighth'
        ET.SubElement(grace,'staff').text=str(n.staff)
        bar.insert(list(bar).index(owner),grace)
        graces[a['input_id']]=(grace,b['input_id'])
        changes[n.uid]=b
        shifts.update(timing)
    layout=[]
    for uid,pitch,attack,at in pieces:
        if uid in changes:
            if not attack:return
            uid,at=changes[uid]['input_id'],changes[uid]['onset_s']
        layout.append((uid,pitch,attack,at))
    trial=Timeline(BytesIO(ET.tostring(root,encoding='utf-8')),layout,score.audio)
    for a,b in zip(score.attacks,trial.attacks,strict=True):
        if (a.pitch,a.quarter,a.length,a.staff,a.voice)!=(b.pitch,b.quarter,b.length,b.staff,b.voice):return
    if len(trial.by_id)!=len(score.by_id) or not set(shifts)<=trial.by_id.keys():return
    from .expression import _measured_graces
    if {e['input_id']for _,e in _measured_graces(trial,clock)}!=set(graces):return
    indices={node:j for j,node in enumerate(root.findall('part/measure/note'))}
    return trial,layout,shifts,{k:(indices[g],head) for k,(g,head) in graces.items()}
