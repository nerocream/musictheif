"""Fit the video clock and absolute keyboard independently of score quantization."""
from bisect import bisect_left,bisect_right

import numpy as np

from fusion.matching import by_pitch,match
from fusion.alignment import _fit
from vision.calibration import Unusable


def _peaks(audio,events,hint):
    """Vote with exact pitches over a broad lead-in, preserving alternative peaks."""
    v = {p:[r['onset_s'] for r in group] for p,group in by_pitch(events).items()}
    centre,radius = (0.,2000) if hint is None else (float(hint),15)
    hist = np.zeros(2*radius+1)
    for r in audio:
        starts = v.get(r['midi'],())
        t = r['onset_s']+centre
        lo,hi = bisect_left(starts,t-.01*radius),bisect_right(starts,t+.01*radius)
        for at in starts[lo:hi]:
            hist[radius+round((at-t)*100)]+=1
    distribution = np.convolve(hist,[1,2,3,4,5,5,5,4,3,2,1],'same')
    for _ in range(2):
        k = int(distribution.argmax())
        if distribution[k]<10:
            break
        yield centre+(k-radius)*.01
        distribution[max(0,k-14):k+15] = 0


def _label(rows,origin,sign):
    return [dict(r,midi=origin+sign*r['lane']) for r in rows if 21<=origin+sign*r['lane']<=108]


def _register(audio,events,hint):
    for shift in _peaks(audio,events,hint):
        coarse = match(audio,events,shift,limit=.105)
        if len(coarse)<4:
            continue
        try:
            shift,rate = _fit(coarse,shift)
        except Unusable:
            continue
        pairs = match(audio,events,shift,rate,limit=.065)
        score = sum(1-.45*(residual/.065)**2 for _,_,residual in pairs)
        yield score,shift,rate,pairs


def _rank(choices,rows,audio,hint):
    ranked = []
    if audio:
        for origin,sign in choices:
            events = _label(rows,origin,sign)
            if len(events)<.9*len(rows):
                continue
            for score,shift,rate,pairs in _register(audio,events,hint):
                ranked.append((score,origin,sign,shift,rate,pairs,events))
    ranked.sort(key=lambda e:e[0],reverse=True)
    return ranked


def _four_lines(choices,rows,audio,hint):
    """Find a clock among fragments without using the verification bars to fit it."""
    anchors=[r for r in rows if r.get('lines')==4 and not r.get('edge_clipped')]
    if len(anchors)<48 or len(anchors)>.9*len(rows):
        return None
    start=anchors[0]['onset_s']
    def block(r):
        return int((r['onset_s']-start)/3.)
    fit=[r for r in anchors if block(r)%2==0]
    if min(len(fit),len(anchors)-len(fit))<24:
        return None
    ranked=_rank(choices,fit,audio,hint)
    if not ranked:
        return None
    score,origin,sign,shift,rate,pairs,_=ranked[0]
    if len(pairs)<.5*len(fit) or (len(ranked)>1 and ranked[1][0]>=.8*score):
        return None
    events=_label(anchors,origin,sign)
    if len(events)<.9*len(anchors):
        return None
    # Match once over the entire shot: an audio onset at a partition edge
    # must never count in both the fitting and the unseen sequence.
    pairs=match(audio,events,shift,rate,limit=.065)
    for parity,count in ((0,len(fit)),(1,len(anchors)-len(fit))):
        sample=[p for p in pairs if block(p[1])%2==parity]
        if (len(sample)<max(24,.5*count) or len({r['midi'] for r,_,_ in sample})<6
                or len({block(b) for _,b,_ in sample})<3):
            return None
        error=float(np.median([abs(e) for _,_,e in sample]))
        if error>.027:
            return None
    verification=dict(method='four_lines',observed=len(rows),anchors=len(anchors),
                      held_out=len(anchors)-len(fit),held_out_matched=len(sample),
                      held_out_median_ms=round(1000*error,2))
    return (score,origin,sign,shift,rate,pairs,events),verification


def assign(board,rows,audio,hint=None):
    """Keep an ambiguous cropped keyboard relative. Never guess an octave."""
    if not rows:
        return [],dict(status='no_motion')
    fixed = board.origin is not None
    if fixed:
        choices = [(board.origin,board.sign)]
    else:
        choices = [(p,1) for p in range(0,121,12)]+[(p,-1) for p in range(4,125,12)]
    ranked=_rank(choices,rows,audio,hint)
    if ranked:
        second = ranked[1][0] if len(ranked)>1 else 0
        result=_accept(ranked[0],second,audio,fixed)
        if result is not None:
            return result
    if len(audio)>=48 and len(rows)>=54 and not getattr(board,'manual',False):
        rescue=_four_lines(choices,rows,audio,hint)
        if rescue is not None:
            best,verification=rescue
            result=_accept(best,0,audio,fixed,verification)
            if result is not None:
                return result
    if fixed:
        return _label(rows,board.origin,board.sign),dict(
            status='mismatch' if audio else 'visual',origin=board.origin,sign=board.sign)
    return [],dict(status='uncertain')


def _accept(candidate,second,audio,fixed,verification=None):
    score,origin,sign,shift,rate,pairs,events = candidate
    distinct = len({r['midi'] for r,_,_ in pairs})
    times = sorted(r['onset_s'] for r,_,_ in pairs)
    matches = len(pairs)
    # A handful of shared chord tones cannot authorize an entire piece.
    lo,hi = min(r['midi'] for r in events),max(r['midi'] for r in events)
    start,end = events[0]['onset_s']-.1,events[-1]['onset_s']+.1
    audible = [r for r in audio if lo<=r['midi']<=hi and start<=r['onset_s']*rate+shift<=end]
    stable = (matches>=max(5,.52*len(events),.32*len(audible))
              and distinct>=3 and times[-1]-times[0]>=.65 and second<.90*score
              and float(np.median([abs(e) for _,_,e in pairs]))<=.037)
    if stable:
        for note,bar,residual in pairs:
            bar.update(input_id=note['input_id'],velocity=note['velocity'],
                       error_ms=round(1000*residual,2))
        sound = sorted(r['onset_s'] for r in audible)
        visual = [(r['onset_s']-shift)/rate for r in events]
        # Local support is independent of overall match rate. In particular,
        # never bridge a cut or extrapolate across an unrelated outro.
        for bar,t in zip(events,visual):
            def count(values):
                return bisect_right(values,t+3.)-bisect_left(values,t-3.)
            i = bisect_left(times,t)
            nearby = min(abs(times[j]-t) for j in (i-1,i) if 0<=j<len(times))
            ok = (nearby<=1.25 and count(times)>=max(3,.48*count(sound),.56*count(visual))
                  and times[0]-.25<=t<=times[-1]+.25)
            if verification:
                # A noisy shot can confirm an existing attack, never add
                # unsupported notes or repeated strikes to the review.
                ok=ok and abs(bar.get('error_ms',float('inf')))<=35.
            bar.update(trusted=bool(ok),audio_onset_s=round(t,6),
                       audio_offset_s=round((bar['offset_s']-shift)/rate,6))
        return events,dict(status='aligned',origin=origin,sign=sign,geometry=fixed,
                           matched=matches,rate=round(rate,8),shift_s=round(shift,6),
                           median_error_ms=round(float(np.median([abs(e) for _,_,e in pairs]))*1000,2),
                           **(verification or {}))


def comparison(events,audio):
    """Only strong, locally corroborated bars can protect or suggest an attack."""
    groups = by_pitch(audio)
    times = {p:[e['onset_s'] for e in group] for p,group in groups.items()}
    end = max((r['offset_s'] for r in audio),default=0.)
    additions,confirmed,conflicts = [],set(),[]
    for r in events:
        if not r.get('trusted') or not r['reliable']:
            continue
        if 'input_id' in r:
            confirmed.add(r['input_id'])
            continue
        pitch = r['midi']
        t,z = r['audio_onset_s'],min(end,r['audio_offset_s'])
        group = groups.get(pitch,[])
        i = bisect_left(times.get(pitch,[]),t)
        if any(abs(e['onset_s']-t)<.078 for e in group[max(i-1,0):i+1]):
            continue
        if i<len(group):
            z = min(z,group[i]['onset_s']-.006)
        if t<0 or z-t<.034:
            continue
        item = dict(onset_s=t,offset_s=round(z,6),midi=pitch,video_s=r['onset_s'],
                    segment=r.get('segment',0),frame=r['first_frame'])
        if i and group[i-1]['offset_s']>t:
            # Same-pitch reattack under sustain: don't create overlapping notes.
            conflicts.append(dict(item,input_id=group[i-1]['input_id']))
        else:
            additions.append(item)
    return dict(confirmed=sorted(confirmed),additions=additions,repeats=conflicts)
