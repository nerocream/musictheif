"""Place written grace attacks on the playback clock, leaving score time intact."""
from collections import Counter,defaultdict
from itertools import groupby
from math import isfinite


def _groups(score,tones,graces):
    """A chord is one stroke. Independent voices at the same tick stay separate."""
    previous = {}
    for bar in score.by_bar:
        pending = defaultdict(list)
        for _,items in groupby(bar,key=lambda n:n.anchor):
            chord = list(items)
            first = chord[0]
            voice = first.staff,first.voice
            if first.uid in graces:
                pending[voice].append(chord)
                continue
            run = pending.pop(voice,[])
            if (run and all(n.start==first.start and n.uid in graces for group in run for n in group)
                    and all(n.length and n.uid in tones for n in chord)):
                yield run,chord,previous.get(voice,[])
            previous[voice] = chord


def _measured(run,head,at,earliest,limit,placed,unused):
    """Require one unclaimed performance event for every grace, in written order."""
    if any(len(group)!=1 for group in run):
        return
    main = placed.get(head[0].uid)
    if not main or 'written_start_s' not in main:
        return
    try:
        origin = float(main['written_start_s'])-at
        struck = float(main['onset_s'])-origin
        if not at-.12<=struck<=limit:
            return
        keys = [group[0].midi for group in run]
        left = max(earliest,at-min(.60,.24*len(run)))
        events = sorted((r for k in set(keys) for r in unused.get(k,())
                         if left<=r['onset_s']-origin<struck),key=lambda r:r['onset_s'])
        if [r['midi'] for r in events]!=keys:
            return
        times = [r['onset_s']-origin for r in events]
        if any(not .014<=b-a<=.28 for a,b in zip(times,times[1:]+[struck])):
            return
        # A repeated-key figure can fill most of the beat before its final,
        # full-sized note. Leave on-grid chords and the other hand alone.
        target = struck if times[-1]>at-.014 else at
        if target<at or (target>at and len(head)!=1):
            return
        strokes = []
        for row,start,after in zip(events,times,times[1:]+[target]):
            stop = float(row['key_up_s'])-origin
            if not isfinite(stop) or stop<=start:
                return
            end = min(max(stop,start+.012),after-min(.008,(after-start)*.10))
            strokes.append((start,end,row['velocity']))
        return strokes,target,[r['input_id'] for r in events]
    except (KeyError,TypeError,ValueError,ArithmeticError):
        return


def _written(count,at,earliest,limit):
    """Steal a short lead-in, borrowing from the main note at the opening."""
    room = min(at-earliest,.075*count)
    delay = 0.
    if room<.026*count:
        delay = min(limit-at,.065*count-room)
    step = (room+delay)/count
    if step<=0:
        return
    return [(at-room+i*step,at-room+(i+.88)*step,None) for i in range(count)],at+delay


def realize(score,tones,starts,graces,fixed,reserved,recording):
    """Adjust the sound events only. Never move a tie or another realized mark."""
    placed,remaining = recording
    unused = defaultdict(list)
    for r in remaining:
        unused[r['midi']].append(r)
    candidates = []
    claims = Counter()
    for run,head,previous in _groups(score,tones,graces):
        if any(n.uid in fixed or n.uid in reserved for group in run for n in group):
            continue
        at = starts[head[0].uid]
        floor = max((tones[n.uid][0]+.014 for n in previous if n.uid in tones),default=0.)
        earliest = min(at,floor)
        span = min(tones[n.uid][1]-at for n in head)
        movable = all(n.uid not in reserved and not n.tied_in and not n.tied_out
                      and tones[n.uid][0]==at for n in head)
        limit = at+max(0.,min(span*.84,span-.018,.24*len(run),.90)) if movable else at
        measured = _measured(run,head,at,earliest,limit,placed,unused)
        if measured:
            claims.update(measured[2])
        candidates.append((run,head,previous,earliest,limit,measured))

    moved,owners = {},{}
    for run,head,previous,earliest,limit,measured in candidates:
        at = starts[head[0].uid]
        if measured and all(claims[i]==1 for i in measured[2]):
            strokes,target,ids = measured
            owners.update({i:head[0].bar for i in ids})
        else:
            # Leave enough of the preceding attack audible, even when a
            # previous grace group also delayed its own principal note.
            for n in previous:
                if n.uid in tones:
                    earliest = max(earliest,(at+tones[n.uid][0])/2)
            if len(run)==1 and earliest<=at-.075:
                continue  # Keep the already scheduled isolated grace or grace chord.
            plan = _written(len(run),at,min(earliest,at),at+(limit-at)*.60)
            if not plan:
                continue
            strokes,target = plan
        for group,(start,end,velocity) in zip(run,strokes):
            for n in group:
                tone = tones[n.uid]
                tone[:2] = round(start,7),round(end,7)
                if velocity is not None and n.elem.get('dynamics') is None:
                    tone[3] = velocity
                graces[n.uid] = tuple(tone)
                # A previous written unison can outlive this short keypress.
                for p in previous:
                    if (p.midi==n.midi and p.uid in tones and p.uid not in reserved
                            and not p.tied_in and not p.tied_out):
                        old = tones[p.uid]
                        if old[0]+.014<start<old[1]:
                            old[1] = round(start-.004,7)
        if target>at:
            for n in head:
                tones[n.uid][0] = moved[n.uid] = round(target,7)
    return moved,owners
