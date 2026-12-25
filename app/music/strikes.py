"""Measured rolled chords. Timing belongs to the existing attack, never the pitch."""
from collections import defaultdict
from bisect import bisect_left
from math import isfinite

PREFIX='shipu-strike-'
RELEASE='shipu-keyup-'


def shortened(note):
    """Duration change in divisions, independent of printed note value."""
    if (not note.elem.get('id','').startswith(RELEASE) or not note.length or
            note.tied_in or note.tied_out or note.rest):return 0.
    try:
        amount=float(note.elem.get('release','0'))
    except (TypeError,ValueError):
        return 0.
    return amount if -.72*note.length<=amount<0 else 0.


def offset(node):
    if not node.get('id','').startswith(PREFIX):return 0.
    try:
        value=float(node.get('attack','0'))
        return value if isfinite(value) else 0.
    except (TypeError,ValueError):
        return 0.


def _separated_members(groups,by_key,clock,audio):
    """An isolated anticipation or repeated lag need not be an arpeggio.

    Demand two agreeing window positions and independent onset evidence.
    Leave uncorroborated asynchrony and key releases alone.
    """
    if not audio or clock.method=='midi':
        return {}
    from fusion.matching import by_pitch
    rows=by_pitch(r for r in audio.get('notes',[]) if r.get('primary'))
    times={k:[r['onset_s'] for r in notes] for k,notes in rows.items()}
    def agrees(n,independent):
        t=n.event['onset_s']
        seq=times.get(n.pitch,())
        j=bisect_left(seq,t-.001)
        if j==len(seq) or abs(seq[j]-t)>.001:
            return False
        r=rows[n.pitch][j]
        return (r.get('issue') in (None,'release') and r.get('second')
                and abs(r.get('second_onset',-1)-t)<=.012
                and (not independent or r.get('supported')))
    repeats=defaultdict(list)
    shifts={}
    for (q,staff,voice),group in groups.items():
        if not 3<=len(group)<=8 or len({n.pitch for n in group})!=len(group):
            continue
        if any(not n.event or n.length<=0 or n.uid is None or
               n.element.find('tie') is not None or n.element.find('grace') is not None
               or n.element.find('notations/arpeggiate') is not None or
               n.element.find('notations/non-arpeggiate') is not None or
               n.element.find('notations/ornaments') is not None or
               n.element.find('notations/glissando') is not None or
               n.element.find('notations/slide') is not None or
               any(k in n.element.attrib for k in ('id','attack','release')) for n in group):
            continue
        played=sorted(group,key=lambda n:n.event['onset_s'])
        ts=[n.event['onset_s'] for n in played]
        beat=float(clock.time(q))
        # A single early strike is distinguishable from a displaced chord
        # only if all other members coincide at the printed pulse. Require a
        # clear, independently supported onset for each key in this case.
        if (.16<beat-ts[0]<=.30 and ts[-1]-ts[1]<=.033
                and max(abs(t-beat) for t in ts[1:])<=.035
                and all(agrees(n,True) for n in played)):
            first=played[0]
            at=float(clock.quarter(ts[0]))
            if (first.bar.start<=at<q and 0<q-at<min(.35,.28*first.length)
                    and all(other is n or (other.bar is not n.bar and
                        (other.quarter>q or other.quarter+other.length<=at))
                        for n in group for other in by_key[n.pitch])):
                shifts.update((x.uid,0.) for x in group)
                shifts[first.uid]=round((at-q)*first.bar.divisions,6)
            continue
        t=ts[-1]
        delay=t-beat
        if (not .040<=delay<=.120 or not .045<=t-ts[0]<=.115
                or ts[-2]-ts[0]>.033 or t-ts[-2]<.030
                or max(abs(s-beat) for s in ts[:-1])>.035):
            continue
        last=played[-1]
        shift=float(clock.quarter(t))-q
        if (not 0<shift<min(.25,last.length*.28)
                or any(n.event['offset_s']<t+.040 or not agrees(n,n is last) for n in group)
                or any(other is not n and (other.bar is n.bar or
                    other.quarter<q<other.quarter+other.length-1e-6 or
                    q<=other.quarter<=q+shift+.015)
                       for n in group for other in by_key[n.pitch])):
            continue
        pitches=sorted(n.pitch for n in group)
        role='top' if last.pitch==pitches[-1] else 'bottom' if last.pitch==pitches[0] else 'inner'
        repeats[staff,voice,last.bar.meter,round(q-last.bar.start,5),role].append((group,last,shift))
    for cases in repeats.values():
        if len({n.bar.start for _,n,_ in cases})>=3:
            for group,n,shift in cases:
                # The native MSCZ translator requires every member of the
                # chord to be marked. Zeroes preserve the printed downbeat.
                shifts.update((x.uid,0.) for x in group)
                shifts[n.uid]=round(shift*n.bar.divisions,6)
    return shifts


def proposals(score,clock,audio=None,*,closing=False):
    by_chord=defaultdict(list)
    by_key=defaultdict(list)
    for n in score.attacks:
        by_chord[n.quarter,n.staff,n.voice].append(n)
        by_key[n.pitch].append(n)
    shifts=_separated_members(by_chord,by_key,clock,audio)
    for group in by_chord.values():
        if not 2<=len(group)<=8 or len({n.pitch for n in group})!=len(group):continue
        if any(not n.event or n.length<=0 or 'attack' in n.element.attrib or 'id' in n.element.attrib
               or any(n.element.find('notations/'+key) is not None for key in
                      ('ornaments','glissando','slide','non-arpeggiate')) for n in group):continue
        explicit=any(n.element.find('notations/arpeggiate') is not None for n in group)
        group.sort(key=lambda n:n.event['onset_s'])
        ts=[n.event['onset_s'] for n in group]
        spread=ts[-1]-ts[0]
        if spread>.32:continue
        if closing and not explicit and group[0].bar is score.bars[-1] and spread<=.05:
            # final_pulse has independently verified each held key. Keep
            # its small attack spread and the common lift in the native file.
            for n,at in zip(group,clock.quarter(ts)):
                shifts[n.uid]=round(float((at-n.quarter)*n.bar.divisions),6)
            continue
        if not explicit:
            # An unmarked roll requires a complete sequence of separated,
            # overlapping strikes in a single pitch direction.
            if len(group)<3 or spread<.13:continue
            if len({n.pitch>p.pitch for n,p in zip(group[1:],group)})!=1:continue
            if not all(.018<=t-s<=.115 for s,t in zip(ts,ts[1:])):continue
            if any(n.event['offset_s']<ts[-1]-.025 for n in group[:-1]):continue
        q=group[0].quarter
        start=float(clock.time(q))
        if ts[0]<clock.seconds[0] or max(abs(t-start) for t in ts)>.32:continue
        # A written roll may begin *before* the beat. Compare both listeners:
        # the flat MIDI chord and the player's default post-beat roll.
        if explicit:
            length=min(float(clock.time(q+n.length))-start for n in group)
            width=min(.15,.055*(len(group)-1),.4*length)
            down=any(n.element.find("notations/arpeggiate[@direction='down']") is not None for n in group)
            order=sorted(group,key=lambda n:n.pitch,reverse=down)
            natural={n.uid:start+width*j/(len(group)-1) for j,n in enumerate(order)}
            if max(max(abs(t-start),abs(t-natural[n.uid])) for n,t in zip(group,ts))<.04:continue
        elif max(abs(t-start) for t in ts)<.110:continue
        target=clock.quarter(ts)
        safe=True
        for j,(n,at) in enumerate(zip(group,target)):
            # Keep the original release and leave room before a repeated key.
            if (at<q and (explicit or start-ts[j]<.012) and
                    any(abs(p.quarter+p.length-q)<1e-6 for p in by_key[n.pitch])):
                target[j]=at=q
            if j and spread>=.028 and target[j-1]>at:target[j]=at=target[j-1]
            if (at<0 or abs(at-q)>1.2 or at>=q+n.length*.82
                    or any(p is not n and p.quarter<q and p.quarter+p.length>at+1e-6
                           for p in by_key[n.pitch])
                    or any(p is not n and q<=p.quarter<=at+.015 for p in by_key[n.pitch])):
                safe=False
                break
        if safe and explicit:
            heard=clock.time(target)
            # Preserve the direction and most of the measured spread. A
            # repeated key may block an anticipation; never reverse the roll.
            # For a measured block chord, clamping one repeated key to the
            # beat can collapse a few ms of jitter. Falling back to a generic
            # arpeggio instead would introduce up to 150 ms of false spread.
            if spread>=.028 and heard[-1]-heard[0]<spread*.55:continue
            if any(abs(at-t)>abs(t-natural[n.uid])+.01 for n,at,t in zip(group,heard,ts)):continue
        if safe:
            shifts.update({n.uid:round(float((at-q)*n.bar.divisions),6) for n,at in zip(group,target)})
    return shifts


def attach(score,shifts):
    for uid,dt in shifts.items():
        note=score.by_id[uid].element
        note.set('id',PREFIX+str(uid))
        note.set('attack',str(dt))
