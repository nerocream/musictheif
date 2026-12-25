"""Check finger hypotheses over consecutive strikes, constrained jointly in chords."""
from bisect import bisect_left,bisect_right
from collections import defaultdict
import math

import numpy as np

from vision.keyboard import key_x
from vision.video import FPS

# Approximate white-key offsets from the middle finger, in keyboard pixels.
_OFFSETS = [-43,-17,0,16,35]
_POS = {p:key_x(p) for p in range(21,109)}


def _wrist(p,side,digit):
    return _POS[p] - (1 if side=='R' else -1)*_OFFSETS[digit-1]


def feasible(p,finger,other,digit,side):
    """Simultaneous hand, no duplicate fingers, no reversed or impossible stretch."""
    if finger==digit or (p-other)*(finger-digit)*(1 if side=='R' else -1)<=0:
        return False
    span = abs(p-other)
    maximum = (7 if min(finger,digit)==1 else 4) + 2.35*abs(finger-digit)
    return span<=maximum and abs(_POS[p]-_POS[other])<159


def _anchors(rows):
    groups = defaultdict(list)
    for r in rows:
        if r.get('finger') and r['midi'] in _POS:
            groups[r['hand']].append(r)
    return {s:([r['video_s'] for r in sorted(a,key=lambda r:r['video_s'])],
               sorted(a,key=lambda r:r['video_s'])) for s,a in groups.items()}


def _continuity(row,side,digit,anchors,flow,good):
    times,near = anchors.get(side,([],[]))
    t,p = row['video_s'],row['midi']
    k = p-21
    pos = _wrist(p,side,digit)
    supports = {}
    frame = row['evidence']['frame']
    for prev in near[bisect_left(times,t-.58):bisect_right(times,t+.58)]:
        if row is prev:
            continue
        dt = t-prev['video_s']
        gap = abs(prev['onset_s']-row['onset_s'])
        other = prev['midi']
        if gap<.038 and not feasible(p,digit,other,prev['finger'],side):
            return -1,0
        i = prev['evidence']['frame']
        lo,hi = sorted((frame,i))
        if hi-lo>15 or not good[lo:hi+1,k].all():
            continue
        # Track the motion of the active keys around the earlier hand position.
        span = flow[lo+1:hi+1,max(0,k-4):min(88,k+5),:]
        shift = 0.
        if len(span):
            weights = span[:,:,0].astype(float)
            motion = (weights*span[:,:,1]).sum(axis=1)/np.maximum(.6,weights.sum(axis=1))
            shift = np.clip(motion,-9.,9.).sum() * (1 if frame>i else -1)
        dist = abs(pos-(_wrist(other,side,prev['finger'])+shift))
        strength = math.exp(-dist/(17+38*abs(dt))-.95*abs(dt))
        if other!=p and digit==prev['finger'] and gap<.15:
            strength *= .28
        if gap<.038:
            strength = max(strength,.62)
        direction = 'chord' if gap<.038 else 'before' if dt>0 else 'after'
        supports[direction] = max(strength,supports.get(direction,0.))
    return min(1.,sum(supports.values())),sum(x>.22 for x in supports.values())


def _hypotheses(row,f,flow,good,anchors):
    e = row['evidence']
    frame,k = e['frame'],row['midi']-21
    if not (0<=frame<len(f) and 0<=k<88 and good[frame,k]):
        return []
    section = flow[max(0,frame-2):frame+3,k]
    movement = float(np.minimum(1.,section[:,0].astype(float).sum()/2))
    adjacent = [j for j in (frame-1,frame+1) if 0<=j<len(f) and good[j,k]]
    results = []
    for key in (1+np.argsort(-f[frame,k,1:])[:3]).tolist():
        value = float(f[frame,k,key])
        if value<.09:
            continue
        side = 'R' if key>5 else 'L'
        finger = (key-1)%5+1
        if e['right' if side=='R' else 'left']<.45:
            continue
        follow,n = _continuity(row,side,finger,anchors,flow,good)
        if follow<0:
            continue
        before = [float(f[j,k,key]) for j in adjacent]
        support = max(before,default=0.)
        agreement = sum(f[j,k].argmax()==key and f[j,k,key]>.24 for j in adjacent)
        rating = .72*value+.13*support+.10*follow+.05*movement
        results.append(dict(hand=side,finger=finger,probability=round(value,4),
                            adjacent=round(support,4),agree=int(agreement),
                            continuity=round(follow,4),anchors=int(n),
                            motion=round(movement,4),rank=round(rating,4)))
    return sorted(results,key=lambda z:-z['rank'])


def _chords(rows):
    group = []
    for row in sorted(rows,key=lambda r:r['onset_s']):
        if group and row['onset_s']-group[0]['onset_s']>=.038:
            yield group
            group = []
        group.append(row)
    if group:
        yield group


def _joint(group):
    """Bounded search over hand/finger alternatives including the abstain choice."""
    fixed = [(r['midi'],r['hand'],r['finger']) for r in group if r.get('finger')]
    beam = [(0.,fixed,[])]
    for r in group:
        opts = r.get('alternatives',[])
        if not opts or r.get('finger'):
            continue
        expanded = []
        for cost,used,choices in beam:
            expanded.append((cost,used,choices))
            for h in opts:
                side,digit = h['hand'],h['finger']
                if any(s==side and not feasible(r['midi'],digit,p,d,side) for p,s,d in used):
                    continue
                gain = h['rank']-.38
                if gain<=0:
                    continue
                expanded.append((cost+gain,[*used,(r['midi'],side,digit)],[*choices,(r,h)]))
        beam = sorted(expanded,key=lambda item:-item[0])[:24]
    return beam[0][2]


def refine(rows,f,good,flow,second=None):
    if flow.shape!=(len(f),88,4) or good.ndim!=2:
        raise ValueError('视频与运动轨迹长度不匹配。')
    anchors = _anchors(rows)
    added = uncertain = blocked = 0
    for r in rows:
        ev = r.get('evidence')
        if (not ev or r.get('finger') or not r.get('hand') or r['reason'] not in
                ('weak_finger','collision','onset_uncertain') or r['midi'] not in _POS):
            continue
        opts = _hypotheses(r,f,flow,good,anchors)
        if opts:
            r['alternatives'] = opts[:2]
        else:
            blocked += 1
    for group in _chords(rows):
        for row,h in _joint(group):
            row['trajectory'] = h
            ev = row['evidence']
            same = (h['hand']==row['hand'] and h['finger']==ev['finger_in_hand'])
            linked = row['source']=='matched'
            strong = (h['probability'] >= (.68 if linked else .74)
                      and h['probability']-max(ev['runner_up'],ev['background'])>=.37)
            safe = (strong and same and h['agree']>=1 and h['motion']>.16
                    and h['anchors']>=1 and h['continuity']>=.54
                    and (h['adjacent']>.53 or h['anchors']>=2)
                    and (not linked or abs(row['residual_ms'])<=48)
                    and ev['onset_prob']>=(.7 if linked else .53)
                    and row['reason']=='weak_finger')
            extra = second[row['input_id']] if second is not None else None
            evidence = (extra or {}).get('evidence') or {}
            confirmed = (extra and extra['hand']==h['hand'] and
                         evidence.get('finger')==ev['finger'] and
                         evidence.get('finger_prob',0)>=.66)
            if extra:
                h['second'] = bool(confirmed)
            if safe and confirmed:
                row.update(finger=h['finger'],reason='candidate',temporal=True)
                added += 1
            else:
                uncertain += 1
    return dict(promoted=added,tentative=uncertain,rejected=blocked)
