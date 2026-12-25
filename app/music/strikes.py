"""Measured rolled chords. Timing belongs to the existing attack, never the pitch."""
from collections import defaultdict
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


def proposals(score,clock):
    by_chord=defaultdict(list)
    by_key=defaultdict(list)
    for n in score.attacks:
        by_chord[n.quarter,n.staff,n.voice].append(n)
        by_key[n.pitch].append(n)
    shifts={}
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
