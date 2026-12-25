"""Locate conflicting attacks by comparing the full performance with score time.

All coordinates belong to an existing input ID. Independent witnesses can veto
a candidate. Never copy a note from another phrase, performance or optical score.
"""
from bisect import bisect_left
from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
from statistics import median

import numpy as np


@dataclass(frozen=True)
class Move:
    anchor: int
    distance: Fraction
    target: float
    basis: str
    bar: str


def _clusters(times):
    """Group near-simultaneous attacks without chaining across a run."""
    a = 0
    for i in range(1,len(times)+1):
        if i==len(times) or times[i]-times[a]>.042:
            yield slice(a,i)
            a=i


def witnesses(folder,events,optical,waterfall):
    """Use one-to-one links to this performance; ignore partial cuts and stale data."""
    from engine import fingerprint
    sheet,confirmed={},set()
    if not optical and not waterfall:return sheet,confirmed
    digest=fingerprint(folder/'performance.mid')
    if isinstance(waterfall,dict) and waterfall.get('performance_sha256')==digest:
        ids=waterfall.get('confirmed')
        if isinstance(ids,list):
            confirmed={i for i in ids if type(i) is int and 0<=i<len(events)}
    if optical:
        try:
            from scorevideo.clock import reference
            info=optical['summary']
            if (info['status']=='ready' and not info['primary'] and info['clock_source']=='audio'
                    and info['compared']['audio']['sha256']==digest
                    and info['xml_sha256']==fingerprint(folder/'scorevideo/score.musicxml')
                    and reference(optical['bars'],info['compared'])=='audio'):
                src=defaultdict(list)
                for r in events:
                    src[(r['midi'],round(r['onset_s'],5))].append(r['input_id'])
                links=defaultdict(list)
                for n in optical['notes']:
                    if not n.get('attack') or 'audio_s' not in n:continue
                    ids=src.get((n['midi'],round(n['audio_s'],5)),())
                    if len(ids)==1:links[ids[0]].append(float(n['q']))
                sheet={i:v[0] for i,v in links.items() if len(v)==1 and np.isfinite(v[0])}
        except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError,ArithmeticError):
            sheet={}
    return sheet,confirmed


def _phrases(signatures,anchor,centers):
    """Compare the same five attack groups elsewhere, allowing a different tempo."""
    index=defaultdict(list)
    for i in range(2,len(signatures)-2):
        if all(j in anchor for j in range(i-2,i+3)):
            prev,now,nxt=(centers[j] for j in (i-1,i,i+1))
            if prev<now<nxt:
                key=tuple(signatures[i-2:i+3])
                index[key].append((i,round(now-prev,6),round(nxt-now,6)))
    return index


def _protected(n):
    return any(n.element.find('notations/'+k) is not None for k in
               ('arpeggiate','non-arpeggiate','glissando','slide','ornaments','technical/fingering'))


def proposals(score,clock,proof=None):
    """Find sparse misplacements hidden below the global 90th percentile."""
    ids=sorted(score.by_id)
    if len(ids)<12 or clock.method=='midi':return {},{}
    notes=[score.by_id[i] for i in ids]
    t=np.asarray([n.event['onset_s'] for n in notes],float)
    q=np.asarray([n.quarter for n in notes],float)
    if not np.all(np.isfinite(t)) or np.any(np.diff(t)<-.001):return {},{}
    delta=clock.time(q)-t
    suspect=np.abs(delta)>.150
    info=dict(positions=len(ids),outliers=int(suspect.sum()),proposed=0)
    if not suspect.any():return {},info
    sheet,waterfall=proof or ({},set())
    groups=list(_clusters(t))
    signatures=[]
    times,centers,anchor={},{},{}
    for k,s in enumerate(groups):
        signatures.append(tuple(sorted(n.pitch for n in notes[s])))
        times[k]=float(median(t[s]))
        good=[i for i in range(s.start,s.stop) if abs(delta[i])<.075]
        if good and len({q[i] for i in good})==1:
            a=min(good,key=lambda i:abs(delta[i]))
            centers[k]=q[a]
            anchor[k]=a
    repeats=_phrases(signatures,anchor,centers)
    keys=list(anchor)
    accepted={}
    vetoes=0
    for k,s in enumerate(groups):
        if not suspect[s].any() or len(set(signatures[k]))!=len(signatures[k]):continue
        if any(_protected(n) for n in notes[s]):continue
        left=bisect_left(keys,k)
        right=left+int(k in anchor)
        if not left or right>=len(keys):continue
        l,r=keys[left-1],keys[right]
        if k-l>4 or r-k>4 or centers[r]<=centers[l]:continue
        if times[r]-times[l]>6 or centers[r]-centers[l]>12:continue
        lo,hi=anchor[l],anchor[r]
        witness=notes[lo].bar
        if (witness.meter,witness.fifths)!=(notes[hi].bar.meter,notes[hi].bar.fifths):continue
        span=centers[r]-centers[l]
        slope=(times[r]-times[l])/span
        if not .165<=slope<=2.1:continue
        interp=centers[l]+(times[k]-times[l])/slope
        supports=[]
        if k in anchor:
            a=anchor[k]
            target=centers[k]
            if not centers[l]<target<centers[r] or abs(interp-target)*slope>.100:continue
            supports.append('chord')
        else:
            # Both surrounding attacks must agree with the global inverse clock.
            # Limit interpolation to ordinary binary and triplet positions.
            a=lo
            unit=float(clock.quarter(times[k]))
            target=min((round(interp*i)/i for i in (2,3,4,6,8,12)),key=lambda v:abs(v-interp))
            if (not centers[l]<target<centers[r] or abs(interp-target)>.055
                    or abs(unit-target)>.095 or abs(float(clock.time(target))-times[k])>.045):continue
            if len({n.staff for n in notes[s]})>1:supports.append('staves')
        if 2<=k<len(groups)-2 and l==k-1 and r==k+1:
            other=[(i,b,c) for i,b,c in repeats.get(tuple(signatures[k-2:k+3]),()) if abs(i-k)>=5]
            if other:
                agree=sum(abs(centers[l]+b-target)<.02 and abs(centers[r]-c-target)<.02
                          for _,b,c in other)
                if agree==len(other):supports.append('repeat')
                elif not agree and len(other)>=2:
                    vetoes+=1
                    continue
        # Compare ratios, not printed bar numbers. An optical edition can count
        # the same passage in half time, or use an anacrusis.
        if ids[lo] in sheet and ids[hi] in sheet:
            qa,qb=sheet[ids[lo]],sheet[ids[hi]]
            linked=[sheet[i] for i in ids[s] if i in sheet]
            if linked and qa<qb:
                if any(abs((v-qa)/(qb-qa)*span+centers[l]-target)>.065 for v in linked):
                    vetoes+=1
                    continue
                supports.append('sheet')
        if any(i in waterfall for i in ids[s]):supports.append('waterfall')
        distance=Fraction(float(target-q[a])).limit_denominator(24)
        if abs(float(distance)+q[a]-target)>.00001:continue
        for i in range(s.start,s.stop):
            n=notes[i]
            if (not suspect[i] or abs(q[i]-target)<.2 or abs(q[i]-target)>8.01
                    or (n.bar.meter,n.bar.fifths)!=(witness.meter,witness.fifths)):continue
            if abs(float(clock.time(target))-t[i])>.064:continue
            # Never move an isolated late attack just because of a rest.
            inverted=q[i]<centers[l]-.08 or q[i]>centers[r]+.08
            if k in anchor:
                if (not inverted and abs(t[i]-t[a])>.023
                        and not (i>a and q[i]<target or i<a and q[i]>target)):continue
                if ids[i] in sheet and ids[a] in sheet and abs(sheet[ids[i]]-sheet[ids[a]])>.02:
                    vetoes+=1
                    continue
            elif (not inverted or not set(supports)&{'staves','repeat','sheet','waterfall'}):
                continue
            accepted[ids[i]]=Move(ids[a],distance,float(target),'+'.join(supports),n.bar.number)
    info.update(proposed=len(accepted),vetoes=vetoes,
                evidence=dict(Counter(v for m in accepted.values() for v in m.basis.split('+'))))
    return accepted,info


def apply_moves(notes,moves):
    """Set the original ID's onset relative to another ID after quantization."""
    rows={n['i']:n for n in notes}
    positions={i:n['on'] for i,n in rows.items()}
    for i,m in moves.items():
        if rows[i]['grace'] or rows[m.anchor]['grace'] or m.anchor in moves:
            raise ValueError('起音位置与装饰音或其他修正冲突')
        target=positions[m.anchor]+m.distance
        if target<0 or (target*8)%1 and (target*12)%1:
            raise ValueError('未找到可记谱的起音位置')
        rows[i]['on']=target



def refine_pulses(score,clock):
    """Correct only verified deviations of ordered attacks. Pin each side.

    One isolated key cannot force a tempo change. Require a tightly grouped
    chord or successive positions, including a measured ritardando at the end.
    No shifts propagate past the next trusted position. Keep the final key-up
    under the control of the independent terminal-release check.
    """
    from .tempo import attacks,Clock,clock_stats
    if clock.method=='midi' or len(score.positions)<12:return None
    x,y=attacks(score)
    delta=y-clock.time(x)
    if not np.isfinite(delta).all() or max(abs(delta))<.080:return None
    normal=np.median(abs(delta))
    threshold=float(np.clip(normal+4*np.median(abs(abs(delta)-normal)),.052,.085))
    groups=defaultdict(list)
    for n in score.attacks:
        if n.event:groups[n.quarter].append(n)
    good=np.ones(len(x),bool)
    chord=np.zeros(len(x),bool)
    for i in np.flatnonzero(abs(delta)>threshold):
        ns=groups[x[i]]
        if (not ns or any(_protected(n) for n in ns)
                or max(n.event['onset_s'] for n in ns)-min(n.event['onset_s'] for n in ns)>.065):
            good[i]=False
            continue
        # Representable in both MusicXML and an exported MIDI.
        b=ns[0].bar
        off=x[i]-b.start
        good[i]=(abs(round(off*b.divisions)-off*b.divisions)<1e-5
                 and abs(round(off*480)-off*480)<1e-5)
        chord[i]=len({n.pitch for n in ns})>1
    focus=np.flatnonzero(good & (abs(delta)>threshold))
    if not len(focus):return None
    cuts=np.flatnonzero(np.diff(focus)>1)+1
    offsets={}
    sections=[]
    for run in np.split(focus,cuts):
        peak=max(abs(delta[run]))
        if len(run)>18 or run[0]==0 or peak<.080:continue
        if not (chord[run].any() or (len(run)>=2 and np.all(delta[run]*delta[run[0]]>0))):continue
        if peak<.15 and (not chord[run].any() or not np.all(delta[run]*delta[run[0]]>0)):continue
        a,b=int(run[0])-1,min(len(x)-1,int(run[-1])+1)
        if (not good[a] or not good[b] or b<=a+1 or np.min(np.diff(y[a:b+1]))<.038
                or any(x[a]<z-1e-5 and x[b]>p+1e-5 for p,z,_ in clock.pauses)):
            continue
        if not good[max(a-1,0):b+2].all():continue
        # Avoid imposing a different pulse on a genuine long rest or breath.
        if (np.max(np.diff(x[a:b+1]))>5. or np.max(np.diff(y[a:b+1]))>3.5
                or max(abs(delta[run]))>1.10):continue
        indices=sorted(set([a,b,*map(int,run)]))
        if any(abs(round(x[j]*480)-x[j]*480)>1e-5 for j in indices):continue
        corrections={x[j]:float(delta[j]) if j in run else 0. for j in indices}
        anchors=np.array(list(corrections))
        grid=np.unique(np.r_[anchors,clock.q[(clock.q>x[a])&(clock.q<x[b])]])
        base=clock.time(grid)
        times=base+np.interp(grid,anchors,list(corrections.values()))
        steps=np.diff(times)/np.diff(grid)
        ratios=np.diff(times)/np.diff(base)
        if peak<.15 and (np.min(ratios)<.71 or np.max(ratios)>1.40):continue
        if (np.min(steps)<.16666 or np.max(steps)>2.75 or np.min(ratios)<.50 or np.max(ratios)>2.25
                or np.any(np.abs(np.diff(np.log(steps)))>np.log(2.45))):
            continue
        # Compare individual attacks, not just a chord median.
        old=np.array([abs(n.event['onset_s']-val) for j,val in zip(run,clock.time(x[run])) for n in groups[x[j]]])
        new=np.array([abs(n.event['onset_s']-y[j]) for j in run for n in groups[x[j]]])
        if np.max(new-old)>.012 or np.mean(new)>.45*np.mean(old):continue
        offsets.update(corrections)
        sections.append(dict(bars=list(dict.fromkeys(groups[x[j]][0].bar.number for j in run)),
                             positions=len(run),members=len(old),peak_ms=round(float(max(old))*1000,1)))
    if not offsets:return None
    nodes=np.array(sorted(offsets))
    grid=np.unique(np.r_[clock.q,nodes])
    times=clock.time(grid)+np.interp(grid,nodes,[offsets[v] for v in nodes],left=0.)
    if not np.isfinite(times).all() or np.min(np.diff(times))<=0:return None
    trial=Clock(grid,times,clock.method,clock.pauses)
    return trial,clock_stats(trial,x,y),sections
