"""Read the final notation through the player without starting an audio device."""
from bisect import bisect_left,bisect_right
from collections import defaultdict

import numpy as np


def _pair(original, actual, tolerance):
    """Match each attack at most once, without stealing a repeated key."""
    times = defaultdict(list)
    for j,(t,key) in enumerate(actual):
        times[key].append((t,j))
    written=defaultdict(list)
    for i,(t,key) in enumerate(original):
        written[key].append((t,i))
    used,claimed=set(),set()
    for key,notes in written.items():
        group=times.get(key,[])
        if not group:continue
        # Matching in chronological order maximizes cardinality at a fixed
        # tolerance. Avoid building every pair in a dense tremolo.
        ordered=[]
        j=0
        for t,i in notes:
            while j<len(group) and group[j][0]<t-tolerance:j+=1
            if j<len(group) and group[j][0]<=t+tolerance:
                ordered.append((i,group[j][1]))
                j+=1
        if len(ordered)!=len(group) or len(ordered)!=len(notes):
            # An unmatched attack should point to the more distant strike.
            # Keep nearest matches only if they do not create extra gaps.
            edges=[]
            for t,i in notes:
                start=bisect_left(group,(t-tolerance,-1))
                stop=bisect_right(group,(t+tolerance,len(actual)))
                if len(edges)+stop-start>16*(len(notes)+len(group)):
                    edges=[]
                    break
                edges.extend((abs(t-when),i,v) for when,v in group[start:stop])
            src,dest=set(),set()
            for _,i,j in sorted(edges):
                if i not in src and j not in dest:
                    src.add(i)
                    dest.add(j)
            if len(src)==len(ordered):
                used.update(src)
                claimed.update(dest)
                continue
        for i,j in ordered:
            used.add(i)
            claimed.add(j)
    return ([v for i,v in enumerate(original) if i not in used],
            [v for j,v in enumerate(actual) if j not in claimed])


def compare(line, rows, origin, *, limit=.160):
    """Report both ID-preserving errors and the actual played set.

    Matching on time alone can accidentally pair a repeated key with a later
    occurrence and hide a displaced bar. Never use this audit to edit pitches.
    """
    from .review import _issue
    original = sorted((r['onset_s']-origin,r['midi']) for r in rows)
    actual = [(t,k) for t,f in zip(line.times,line.frames) for k in sorted(f.attacks)]
    times = [t for t,_ in actual]
    missing,extra = _pair(original,actual,limit)
    def bar(t):
        return line.numbers[max(0,bisect_right(line.bars,t)-1)]
    errors = []
    wrong,late,early = 0,0,0
    drift = defaultdict(list)
    for r in rows:
        i = r.get('xml_index')
        if i is None:
            continue
        if line.pitches.get(i)!=r['midi']:
            wrong += 1
            continue
        delta = line.sounding_start(i)+origin-r['onset_s']
        errors.append(abs(delta))
        if abs(delta)>limit:
            late += int(delta>0)
            early += int(delta<0)
            drift[r['bar']].append(delta)
    gaps = set()
    possible = set()
    for t,k in missing:
        left,right = bisect_left(times,t-limit),bisect_right(times,t+limit)
        if left==right and 0<left<len(times) and times[left]-times[left-1]>.45:
            gaps.add(bar(t))
        # A single isolated semitone or octave difference is worth checking.
        # Multiple candidates in a chord are ambiguous, so do not suggest one.
        near = extra[bisect_left(extra,(t-.055,-1)):bisect_right(extra,(t+.055,128))]
        if len(near)==1 and abs(near[0][1]-k) in (1,12):
            when = near[0][0]
            if bisect_right(missing,(when+.055,128))-bisect_left(missing,(when-.055,-1))==1:
                possible.add(bar(t))
    issues = []
    for number in line.numbers:
        offsets = drift.get(number)
        if offsets:
            worst = round(1000*max(map(abs,offsets)))
            issues.append(_issue('节奏','回放起音与演奏错位',number,
                       f'有 {len(offsets)} 次起音相差超过 {round(limit*1000)} 毫秒，最大差值 {worst} 毫秒。请核对节拍和休止。',priority=3))
        if number in gaps:
            issues.append(_issue('节奏','回放可能漏掉起音',number,
                       '谱面连续一段时间没有起音，演奏记录中仍有击键。请核对休止、延音线与连音。',priority=3))
        if number in possible:
            issues.append(_issue('音符','回放与演奏可能相差半音或八度',number,
                       '同一时刻有一处未配对的音高差异，请核对临时记号和八度线。',priority=3))
    median,p90,peak = (np.quantile(errors,[.5,.9,1])*1000 if errors else [0.,0.,0.])
    report = dict(status='ready',source_attacks=len(original),played_attacks=len(actual),
                  tracked=len(errors),early=early,late=late,limit_ms=round(limit*1000),
                  median_ms=round(float(median),2),p90_ms=round(float(p90),2),max_ms=round(float(peak),2),
                  drift_bars=len(drift),gap_bars=len(gaps),pitch_bars=len(possible),
                  unmatched=len(missing),extra=len(extra),id_conflicts=wrong)
    return report,issues


def verify(file, rows, origin):
    from pianoplayer import Timeline
    return compare(Timeline.printed(file,articulation=rows),rows,float(origin))
