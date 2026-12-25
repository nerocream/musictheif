"""Strict local fingering review, applied only to newly inferred suggestions.

Both PianoLite windows share a model. Their agreement is a gate, not two
independent probabilities. Only a distinct, sustained fingertip contact can
supplement them. No hand annotations or score edits are read or written here.
"""
from bisect import bisect_left, bisect_right
import math

import numpy as np

from vision.keyboard import key_x
from vision.video import FPS
from .sequence import feasible

CONTACT_LAG = -.038
CHORD_S = .038


def _measure(row, other, stats, track, good):
    ev = row.get('evidence')
    if (not ev or row.get('reason') not in ('candidate','weak_hand','weak_finger','collision')
            or abs(row.get('residual_ms') or 0) > 55):
        return None
    pitch = row['midi']
    if not 21 <= pitch <= 108:
        return None
    # The visual onset peak lags contact by about one PianoLite frame.
    fps = track.summary['fps']
    t = row['onset_s']*stats['rate'] + stats['shift_s'] + CONTACT_LAG
    hold = max(.045, min(.16, row['offset_s']-row['onset_s']))
    lo = max(0, math.ceil((t-.034)*fps))
    hi = min(len(track.xy), math.floor((t+hold)*fps)+1)
    if hi-lo < 2:
        return None
    # Avoid crossing a cut, a hidden key, or the boundary of the reliable view.
    first,last = round(lo*FPS/fps),round((hi-1)*FPS/fps)
    if last >= len(good) or not good[first:last+1,pitch-21].all():
        return None
    dt = np.arange(lo,hi)/fps-t
    black = pitch%12 in (1,3,6,8,10)
    x,y = track.xy[lo:hi].astype(float).transpose(2,0,1)
    dx = x-key_x(pitch,52)
    dy = np.maximum(0,np.maximum((-.1 if black else .23)-y, y-(.60 if black else 1.035)))
    distance = (dx/(.275 if black else .325))**2 + (dy/.115)**2
    raw = np.nan_to_num(np.exp(-.5*distance))*np.repeat(track.confidence[lo:hi],5,axis=1)**.45
    weights = np.exp(-.5*((dt-.018)/.061)**2)
    support = (raw*(weights/weights.sum())[:,None]).sum(axis=0)
    z,runner = np.argsort(-support)[:2]
    votes = int(((raw[:,z]>.37) & (np.argmax(raw,axis=1)==z)).sum())
    if votes < 2:
        return None
    code = int(z)+1
    agrees = ev['finger']==code and (other.get('evidence') or {}).get('finger')==code
    best = float(support[z])
    margin = best-float(support[runner])
    return dict(hand='R' if z>=5 else 'L', finger=int(z)%5+1, votes=votes,
                margin=margin, onset=float(raw[:3,z].max()), same=bool(agrees),
                rank=margin+.25*best+.26 if agrees else 0.)


def _record(measure, action):
    return dict(action=action, hand=measure['hand'], finger=measure['finger'],
                votes=measure['votes'], margin=round(measure['margin'],4),
                matches_both=measure['same'])


def review(rows, second, stats, track, good):
    """Resolve conflicts first, then take strongest physically compatible additions."""
    order = sorted(range(len(rows)), key=lambda i: rows[i]['onset_s'])
    times = [rows[i]['onset_s'] for i in order]
    active = {i:(r['hand'],r['finger']) for i,r in enumerate(rows) if r.get('finger')}
    changes, proposals = {}, []
    deferred = blocked = promoted = confirmed = 0
    for i,r in enumerate(rows):
        m = _measure(r, second[r['input_id']], stats, track, good)
        if not m:
            continue
        strong = m['same'] and m['onset']>=.45 and m['rank']>=1.
        if i in active:
            if active[i] == (m['hand'],m['finger']):
                if strong:
                    changes[i] = dict(contact=_record(m,'confirmed'))
                    confirmed += 1
            elif m['margin'] >= .38:
                old_hand,old_finger = active.pop(i)
                data = _record(m,'conflict')
                data.update(original_hand=old_hand, original_finger=old_finger)
                changes[i] = dict(hand=old_hand if old_hand==m['hand'] else None,
                                  finger=None, reason='contact_conflict', contact=data)
                deferred += 1
            continue
        if strong and r.get('hand') in (None,m['hand']):
            proposals.append((i,m))
    for i,m in sorted(proposals,key=lambda item:-item[1]['rank']):
        side,digit = m['hand'],m['finger']
        t = rows[i]['onset_s']
        around = order[bisect_left(times,t-CHORD_S):bisect_right(times,t+CHORD_S)]
        if any(j in active and active[j][0]==side and abs(t-rows[j]['onset_s'])<CHORD_S
               and not feasible(rows[i]['midi'],digit,rows[j]['midi'],active[j][1],side)
               for j in around):
            blocked += 1
            continue
        active[i] = side,digit
        changes[i] = dict(hand=side, finger=digit, reason='candidate', contact=_record(m,'added'))
        promoted += 1
    # Apply only after the whole review succeeds, including all chord checks.
    for i,change in changes.items():
        rows[i].update(change)
    return dict(track.summary, policy='strict', confirmed=confirmed, promoted=promoted, deferred=deferred, blocked=blocked)
