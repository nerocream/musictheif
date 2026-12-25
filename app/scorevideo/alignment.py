"""Compare printed attacks against existing performances. No cross-source note edits."""
from bisect import bisect_left
from collections import defaultdict
from statistics import median
import numpy as np


def midi_notes(path):
    import mido
    t=0.
    result=[]
    for msg in mido.MidiFile(path):
        t+=msg.time
        if msg.type=='note_on' and msg.velocity and msg.channel!=9:
            result.append((t,msg.note))
    return result


def _chords(events):
    groups=[]
    for t,key in sorted(events):
        if not groups or t-groups[-1][0][0]>.038:
            groups.append(([t],{key}))
        else:
            groups[-1][0].append(t)
            groups[-1][1].add(key)
    return [(median(ts),keys) for ts,keys in groups]


def _path(written,played,prior):
    """Semi-global sequence alignment. Free outside the visible row, gaps inside."""
    n,m=len(written),len(played)
    if n<3 or m<3 or m*n>12_000_000:return [],False
    index=defaultdict(list)
    for j,(_,pitches) in enumerate(played):
        for p in pitches:index[p].append(j)
    size=np.array([len(p) for _,p in played],dtype=np.float32)
    gap=1.06
    steps=np.arange(m,dtype=np.float32)*gap
    previous=np.zeros(m+1,dtype=np.float32)
    back=np.empty((n,m),np.uint8)
    for i,(_,chord) in enumerate(written):
        hits=np.zeros(m,dtype=np.float32)
        for k in chord:hits[index[k]]+=1
        # A visible melody can match a richer arrangement, but cannot justify
        # deleting the accompaniment or choosing among equivalent repeats.
        bonus=hits*(2.5/(len(chord)+size)+1.85/len(chord))-1.17
        diagonal=previous[:-1]+bonus
        up=previous[1:]-gap
        raw=np.maximum(up,diagonal)
        current=np.maximum.accumulate(raw+steps)-steps
        back[i]=np.where(current>raw+.006,2,up>diagonal)
        previous[1:]=current
        previous[0]-=gap
    scores=previous[1:]
    best=float(scores.max())
    candidates=np.flatnonzero(scores>=best-.35)
    if not len(candidates) or best<2:return [],False
    if prior is None:
        j=int(candidates[0])
    else:
        j=int(min(candidates,key=lambda k:abs(k-prior-n+1)))
    ambiguous=any(abs(k-j)>max(3,n*.67) for k in candidates)
    i=n-1
    pairs=[]
    while i>=0 and j>=0:
        move=back[i,j]
        if move==0:
            if written[i][1]&played[j][1]:pairs.append((i,j))
            i-=1
            j-=1
        elif move==1:i-=1
        else:j-=1
    pairs.reverse()
    if ambiguous and prior is not None and pairs and abs(pairs[0][1]-prior)<=max(3,n*.1):
        ambiguous=False
    return pairs,ambiguous


def _fit(written,played,pairs,bars):
    from music.tempo import fit
    x=np.array([written[i][0] for i,j in pairs])
    y=np.array([played[j][0] for i,j in pairs])
    if len(pairs)<4 or x[-1]-x[0]<1 or not .145<(y[-1]-y[0])/(x[-1]-x[0])<3.2:
        return None
    knots=np.unique([b['q'] for b in bars]+[bars[-1]['q']+bars[-1]['length']])
    if len(pairs)>=max(12,4*len(bars)):
        # Interior anchors allow local rubato when there is enough independent
        # evidence. Keep out-of-fit attacks for validation below.
        knots=np.unique(np.r_[knots,[b['q']+b['length']*.5 for b in bars if b['length']>=2]])
    if len(knots)<3:
        knots=np.array([knots[0],np.mean(knots),knots[-1]])
    # Do not validate a flexible clock only against the points used to fit it.
    validation=np.arange(2,len(x)-1,4) if len(x)>=9 else np.array([],dtype=int)
    if len(validation):
        take=np.ones(len(x),bool)
        take[validation]=False
        trial=fit(x[take],y[take],knots)
        if np.median(abs(trial.time(x[validation])-y[validation]))>.155:return None
    clock=fit(x,y,knots)
    errors=np.abs(clock.time(x)-y)
    if np.median(errors)>.10 or np.mean(errors>.21)>.28:return None
    return clock


def _row(notes,bars,events,played,prior):
    positions=defaultdict(set)
    for n in notes:positions[n['q']].add(n['midi'])
    written=sorted(positions.items())
    pairs,ambiguous=_path(written,played,prior)
    if len(pairs)<max(.52*len(written),4) or ambiguous:
        return None
    if len(set().union(*(written[i][1]&played[j][1] for i,j in pairs)))<3:
        return None
    clock=_fit(written,played,pairs,bars)
    if clock is None:return None
    q0,q1=bars[0]['q'],bars[-1]['q']+bars[-1]['length']
    a,z=map(float,clock.time([q0,q1]))
    left=bisect_left(events,(a-.052,))
    right=bisect_left(events,(z-.052,))
    by_pitch=defaultdict(list)
    for j in range(left,right):by_pitch[events[j][1]].append(j)
    predicted=clock.time([n['q'] for n in notes])
    verified={}
    taken=set()
    for n,t in zip(notes,predicted):
        possible=[j for j in by_pitch[n['midi']] if j not in taken and abs(events[j][0]-t)<.117]
        if not possible:continue
        j=min(possible,key=lambda k:abs(events[k][0]-t))
        taken.add(j)
        verified[n['uid']]=j
    coverage=len(verified)/len(notes)
    if coverage<.62 or (len(verified)<.48*(right-left) and coverage<.84):
        return None
    detail={}
    for b in bars:
        b0,b1=map(float,clock.time([b['q'],b['q']+b['length']]))
        in_bar=[n for n in notes if n['bar']==b['number']]
        missing=[n['uid'] for n in in_bar if n['uid'] not in verified]
        extra=[events[j][1] for j in range(left,right) if j not in taken and b0-.052<=events[j][0]<b1-.052]
        detail[b['number']]=dict(start_s=round(max(0,b0),4),end_s=round(max(0,b1),4),
            matched=len(in_bar)-len(missing),total=len(in_bar),missing=missing,extra=extra)
        detail[b['number']]['knots']=[[round(float(q),6),round(float(t),5)]
            for q,t in zip(clock.q,clock.seconds) if b['q']<q<b['q']+b['length']]
    return detail,pairs[-1][1]+1,{k:round(events[j][0],5) for k,j in verified.items()}


def compare(bars,notes,events,source):
    events=sorted(events)
    played=_chords(events)
    by_row=defaultdict(list)
    in_row=defaultdict(list)
    for b in bars:by_row[b['row']].append(b)
    for n in notes:
        if n['attack']:in_row[n['row']].append(n)
    previous=0
    links={}
    count=0
    for row,section in by_row.items():
        result=_row(in_row[row],section,events,played,previous)
        if not result:
            previous=None
            continue
        detail,previous,matched=result
        for b in section:b[source]=detail[b['number']]
        links.update(matched)
        count+=len(section)
    for n in notes:
        if n['uid'] in links:n[source+'_s']=links[n['uid']]
    total=sum(n['attack'] for n in notes)
    return dict(status='aligned' if count==len(bars) else 'partial' if count else 'mismatch',
                matched=len(links),total=total,bars=count,events=len(events))
