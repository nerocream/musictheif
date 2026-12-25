"""Sparse, local, independent probes for keyboard graphics, score regions and hands."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from importlib.util import find_spec

import cv2
import numpy as np

from engine import executable
from .video import frames, media_info, preview, timed_frames


@dataclass
class Scene:
    info: dict
    samples: list
    boards: list


def _sample(src, binary, seconds):
    # Include the middle and end even when the first frame is a title.
    if seconds:
        n = min(13,max(6,round(seconds/28)+6))
        times = np.linspace(.04,.95,n)*seconds
    else:
        times = [0.,.7,2.,5.,10.,20.,45.,90.]
    first=preview(src,0,binary)
    h,w=first.shape[:2]
    scale=min(1.,1280/w,1080/h)
    size=(round(w*scale),round(h*scale))
    del first
    def at(t):
        try:
            with timed_frames(src,size,binary=binary,start=float(t),limit=1) as stream:
                return next(stream,None)
        except (ValueError,OSError):
            return None
    with ThreadPoolExecutor(2,thread_name_prefix='scene') as pool:
        found = [r for r in pool.map(at,times) if r]
    if not found:
        raise ValueError('没有读到可用的视频画面。')
    unique=[]
    for t,pic in found:
        if not unique or t-unique[-1][0]>.001:
            unique.append((t,pic))
    return unique,(w,h)


def _regions(samples):
    # A separate optional reader can mask a printed score without precluding
    # falling bars elsewhere on the same frame. Boxes are full-frame fractions.
    if find_spec('scorevideo') is None:
        return []
    from scorevideo import locate
    result = []
    for region in locate(samples):
        x0,y0,x1,y1 = map(float,region['box'])
        t,z = float(region['start_s']),float(region['end_s'])
        confidence = float(region['confidence'])
        if (0<=x0<x1<=1 and 0<=y0<y1<=1 and 0<=t<z and np.isfinite(z)
                and .5<=confidence<=1):
            result.append(dict(start_s=t,end_s=z,box=[x0,y0,x1,y1],confidence=confidence))
    return result


def _hand_ranges(src,binary,size,runtime,hits,seconds):
    """Refine intermittent sections at 1 Hz. Keep context for the model windows."""
    w,h = size
    scale = min(1.,896/w)
    size = (round(w*scale),round(h*scale))
    active = list(hits)
    with frames(src,size,color=True,binary=binary,fps=1) as stream, runtime.tracker() as locate:
        for i,pic in enumerate(stream):
            found=locate(cv2.cvtColor(pic,cv2.COLOR_BGR2RGB),i*1000)
            if any(score>=.50 for score,_ in found.values()):
                active.append(i+.5)
    ranges=[]
    for t in sorted(active):
        a,b=max(0.,t-1.6),min(seconds,t+1.6)
        if ranges and a-ranges[-1][1]<1.2:
            ranges[-1][1]=max(ranges[-1][1],b)
        else:
            ranges.append([a,b])
    if ranges[0][0]<1.2:ranges[0][0]=0.
    if seconds-ranges[-1][1]<1.2:ranges[-1][1]=seconds
    if seconds-sum(b-a for a,b in ranges)<1.2:
        return []
    return [[round(a,3),round(b,3)] for a,b in ranges]


def _probe_hands(src,binary,samples,boards,seconds):
    """Use only a handful of local landmark observations before a full pass.

    No face/skin-colour rules. Keep the original camera view available when a
    split screen contains a second keyboard or the first one is a graphic.
    """
    from .hand_runtime import Runtime
    runtime = Runtime()
    hits,centres = [],[]
    # IMAGE mode loads the detector once while keeping every frame independent.
    with runtime.tracker(stills=True) as detect:
        for (t,pic),board in zip(samples,boards):
            h,w = pic.shape[:2]
            first = (max(0,int(board.line-2.5*board.step)) if board else h//3)
            found = []
            for a in dict.fromkeys((0,first)):
                if h-a<44:
                    continue
                rgb = cv2.cvtColor(pic[a:],cv2.COLOR_BGR2RGB)
                for confidence,points in detect(rgb).values():
                    xy = np.asarray(points,float)
                    xy[:,1] = (a+xy[:,1]*(h-a))/h
                    if (confidence<.54 or not np.isfinite(xy).all()
                            or np.ptp(xy,axis=0).max()<.011
                            or ((xy<-.03)|(xy>1.03)).sum()>2):
                        continue
                    found.append(xy)
                if found:
                    break
            if found:
                hits.append(round(t,3))
                centres.append(sorted(found,key=lambda v:v[:,0].mean()))
    moving = any(len(p)!=len(q) or np.max(np.abs(np.array(p)-np.array(q)))>.012
                 for p,q in zip(centres,centres[1:]))
    state = 'detected' if moving else 'static' if len(hits)>1 else 'uncertain' if hits else 'absent'
    ranges=[]
    if hits and len(hits)<len(samples) and seconds and seconds>=7 and state!='static':
        ranges=_hand_ranges(src,binary,samples[0][1].shape[1::-1],runtime,hits,seconds)
    return dict(status=state,hits=len(hits),times_s=hits,motion=bool(moving),ranges_s=ranges)


def inspect_video(src,*,fingers=True,bars=True,manual=None,sheet=True,emit=lambda s:None):
    """Probe once for all consumers. A failed optional probe never discards audio."""
    from waterfall.geometry import locate,manual_board
    from waterfall.tracker import bar_evidence
    binary = executable('ffmpeg')
    info = media_info(src,binary)
    samples,original = _sample(src,binary,info['duration_s'])
    size = samples[0][1].shape[1::-1]
    info.update(source_size=original,size=size,samples_s=[round(t,4) for t,_ in samples])
    try:
        info['regions'] = _regions(samples) if sheet or bars else []
    except Exception as exc:
        info.update(regions=[],score_probe_error=type(exc).__name__)
    boards = [locate(pic) for _,pic in samples] if bars or fingers else [None]*len(samples)
    info['keyboard_samples'] = sum(b is not None for b in boards)
    if fingers:
        try:
            info['hands'] = _probe_hands(src,binary,samples,boards,info['duration_s'])
        except Exception as exc:
            info['hands'] = dict(status='unavailable',reason=type(exc).__name__)
    else:
        info['hands'] = dict(status='off')
    segments = []
    if manual:
        board = manual_board(size,manual)
        segments.append((0.,None,board))
    elif bars and any(boards):
        active = []
        # A rough temporal background removes fixed logos, instrument trim
        # and stationary reflections. Bound the stack even on long recordings.
        background = np.median([frame for _,frame in samples[::max(1,len(samples)//5)]],
                               axis=0).astype(np.uint8)
        for (t,pic),board in zip(samples,boards):
            if board is None:
                continue
            count = bar_evidence(pic,board,t,info['regions'],background)
            active.append((t,board,count))
        info['bar_samples'] = sum(n>0 for t,b,n in active)
        # Require independent observations of a bar-like silhouette. The final
        # decision still requires a measured *downward* delay across scan lines.
        groups = []
        for t,board,count in active:
            if not groups or not groups[-1][-1][1].similar(board):
                groups.append([])
            groups[-1].append((t,board,count))
        for group in groups:
            if sum(n>0 for _,_,n in group)<2 and max(n for _,_,n in group)<3:
                continue
            if len(group)==1 and len(active)>2 and group[0][2]<3:
                continue
            centre = np.median([b.line for _,b,_ in group])
            representative = min((b for _,b,_ in group),
                                 key=lambda b:(b.origin is None,abs(b.line-centre)))
            if segments and representative.similar(segments[-1][2]):
                previous = group[-1][0]
                continue
            if segments:
                start = (previous+group[0][0])/2
                segments[-1] = (segments[-1][0],start,segments[-1][2])
            else:
                start = 0.
            segments.append((start,None,representative))
            previous = group[-1][0]
    info['segments'] = [dict(start_s=a,end_s=b,board=asdict(board)) for a,b,board in segments]
    return Scene(info,samples,segments)
