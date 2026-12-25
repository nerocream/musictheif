"""Join by musical pitch and physical onset, never by row number or staff."""
from bisect import bisect_left, bisect_right
from collections import defaultdict


def performance(path):
    # Use DuET's own FIFO pairing, tempo changes, validity rules and input IDs.
    from duet.midi import read_performance_midi
    data=read_performance_midi(path)
    return [dict(input_id=i,midi=int(p),onset_s=float(a),offset_s=float(b),velocity=int(v))
            for i,(p,a,b,v) in enumerate(zip(data['ref_pitch'],data['ref_onset'],
                                              data['ref_offset'],data['ref_vel']))]


def by_pitch(rows):
    index=defaultdict(list)
    for row in rows:
        index[row['midi']].append(row)
    for group in index.values():
        group.sort(key=lambda r:r['onset_s'])
    return index


def distances(group):
    a=[r['onset_s'] for r in group]
    return [min(x-a[i-1] if i else 1., a[i+1]-x if i+1<len(a) else 1.)
            for i,x in enumerate(a)]


def match(audio,visual,shift=0.,rate=1.,limit=.080,strict=True,transpose=0):
    """Residual = visual time minus predicted visual time.

    Half-neighbour windows on BOTH sides force a unique order-preserving
    correspondence. Duplicate simultaneous unisons intentionally remain blank.
    """
    vis=by_pitch(v for v in visual if v['visible'])
    pairs=[]
    for p,aa in by_pitch(audio).items():
        vv=vis.get(p+transpose)
        if not vv:
            continue
        vt=[v['onset_s'] for v in vv]
        agap,vgap=distances(aa),distances(vv)
        prev=-1
        for i,a in enumerate(aa):
            t=a['onset_s']*rate+shift
            lo=max(prev+1,bisect_left(vt,t-limit))
            hi=bisect_right(vt,t+limit)
            if lo>=hi:
                continue
            j=min(range(lo,hi),key=lambda k:abs(vt[k]-t))
            delta=vt[j]-t
            if strict and abs(delta)>=.5*min(agap[i]*rate,vgap[j]):
                continue
            pairs.append((a,vv[j],delta))
            prev=j
    return sorted(pairs,key=lambda x:x[0]['input_id'])
