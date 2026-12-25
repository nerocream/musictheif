"""Per-note evidence gates. Keep guided hints separate from independent detections."""
from vision.pianolite import evidence
from vision.video import FPS
from .matching import by_pitch,distances

HAND_MIN=.61
FINGER_MIN=.78


def _guess(p,fingers,good,t,key,gap,linked):
    frame=round(t*FPS)
    if not 0<=key<88 or gap<=0:
        return None
    if good.ndim==2:
        good=good[:,key]
    if not (0<=frame<len(good) and good[frame]):
        return None
    # Restrict prompts to a unique neighbourhood of this attack. A guided
    # peak can suggest a finger but never prove a missing or extra pitch.
    candidates=[z for z in (frame-1,frame,frame+1)
                if 0<=z<len(good) and good[z] and abs(z/FPS-t)<min(.061,.5*gap)]
    if linked:
        onset_frame=round(linked['onset_s']*FPS)
        if not 0<=onset_frame<len(good) or not good[onset_frame]:
            return None
        if not candidates or abs(onset_frame-frame)>1:
            candidates=[onset_frame]
        else:
            candidates=[z for z in candidates if abs(z-onset_frame)<=1]+[onset_frame]
    if not candidates:
        return None
    z=max(candidates,key=lambda x:p[x,0,key])
    ev=evidence(fingers[z,key])
    ev.update(frame=z,onset_prob=round(float(p[z,0,key]),5))
    return ev


def classify(audio,pairs,trusted,alignment,p,fingers,good):
    shift,rate=alignment['shift_s'],alignment['rate']
    gaps={}
    for group in by_pitch(audio).values():
        gaps.update({r['input_id']:g*rate for r,g in zip(group,distances(group))})
    matches={a['input_id']:(v,err) for a,v,err in pairs}
    rows=[]
    last={}
    for a in audio:
        i=a['input_id']
        linked,delta=matches.get(i,(None,None))
        t=rate*a['onset_s']+shift
        vtime=linked['onset_s'] if linked else t
        row=dict(a,video_s=round(vtime,5),visual_id=linked['id'] if linked else None,
                 residual_ms=round(delta*1000,2) if linked else None,
                 source='none',hand=None,finger=None,reason='not_aligned',evidence=None)
        rows.append(row)
        frame=round(vtime*FPS)
        if (good.ndim==2 and (not 21<=a['midi']<=108 or not 0<=frame<len(good)
                              or not good[frame,a['midi']-21])):
            row.update(reason='out_of_view')
            continue
        if i not in trusted:
            continue
        ev=_guess(p,fingers,good,t,a['midi']-21,gaps[i],linked)
        if not ev:
            row['reason']='ambiguous'
            continue
        row.update(evidence=ev,source='matched' if linked else 'guided',reason='weak_hand')
        side='R' if ev['right']>ev['left'] else 'L'
        hand_score=max(ev['left'],ev['right'])
        if hand_score<HAND_MIN or ev['background']>=hand_score:
            continue
        if not linked and ev['onset_prob']<.38:
            continue
        row.update(hand=side,reason='weak_finger')
        if ((ev['hand']==1)!=(side=='R') or
                ev['finger_prob']<(FINGER_MIN if linked else .83) or
                ev['finger_prob']-max(ev['runner_up'],ev['background'])<.32):
            continue
        if linked and abs(delta)>.055:
            row['reason']='onset_uncertain'
            continue
        row.update(finger=ev['finger_in_hand'],reason='candidate')
        # A single finger assigned to two distinct simultaneous strikes is
        # a conflict even if both softmax values are large.
        code=(side,row['finger'])
        prev=last.get(code)
        if prev and a['onset_s']-prev['onset_s']<.034:
            prev.update(finger=None,reason='collision')
            row.update(finger=None,reason='collision')
        last[code]=row
    return rows
