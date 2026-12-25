"""Bounded-frame adapter for the pinned PianoVid-R joint checkpoint.

Matches the reference predictor's 25-frame overlapping windows, final window,
averaging and decoding. No training dependencies or online model downloads.
"""
from collections import deque
from itertools import groupby
import csv
import sys
import time

import numpy as np
import yaml

from engine import bundle,read_weights
from compute import memory_tight
from .calibration import Unusable
from .keyboard import geometry_fit
from .video import FPS, Rectifier, frames,camera_at,in_hand_range

CLIP=25
STRIDE=21
THRESHOLD=.70


def load_model(device):
    root=bundle('pianolite_code')
    if str(root) not in sys.path:
        sys.path.insert(0,str(root))
    from pianolite.model import build_model
    cfg=yaml.safe_load((root/'configs/pianovid_r/pianolite_joint.yml').read_bytes())
    cfg['model']['kwargs']['verbose']=False
    net=build_model(cfg['model'])
    path=bundle('pianolite')/'pianolite_joint_pianovid_r.pth'
    weights=read_weights(path)
    net.load_state_dict(weights,strict=True,assign=True)
    return net.eval().to(device)


def windows(stream, *, share=False):
    buf=deque(maxlen=CLIP)
    last=-1
    n=0
    for frame in stream:
        buf.append(frame)
        n+=1
        if n>=CLIP and (n-CLIP)%STRIDE==0:
            last=n-CLIP
            yield last,tuple(buf) if share else np.stack(buf)
    if n<CLIP:
        raise Unusable('可见画面不足一秒。')
    if last!=n-CLIP:
        yield n-CLIP,tuple(buf) if share else np.stack(buf)


def _batch_input(batch, device):
    """Keep CPU interpolation exact, limiting full-sized host buffers in CUDA mode."""
    import torch
    import torch.nn.functional as F
    def resize(clips):
        # The two CUDA windows share read-only frame references. Materialize
        # just one 25-frame clip at a time, including the final partial batch.
        frames=clips[0] if len(clips)==1 else np.stack(clips)
        if isinstance(frames,tuple):
            frames=np.stack(frames)
        x=torch.from_numpy(frames).reshape(-1,1,144,800)
        x=F.interpolate(x.float().div_(255.),size=(144,792),mode='bilinear',
                        align_corners=False,antialias=True)
        return F.pad(x,(9,9)).reshape(len(clips),CLIP,1,144,810)

    if device!='cuda' or len(batch)==1:
        return resize(batch).to(device)
    target=torch.empty((len(batch),CLIP,1,144,810),device=device,dtype=torch.float32)
    for i,clip in enumerate(batch):
        target[i].copy_(resize([clip])[0])
    return target


def _forward(model, batch, device):
    import torch
    x=_batch_input(batch, device)
    mixed=device=='cuda' and torch.cuda.is_bf16_supported()
    with torch.inference_mode(),torch.autocast('cuda',enabled=mixed,dtype=torch.bfloat16):
        raw=model(x).float()
        probs=raw.sigmoid()
        probs[:,:,3]=raw[:,:,3].clamp(0.,1.)
        fingers=model.last_finger_logits.float().softmax(-1)
        return probs.cpu().numpy(),fingers.cpu().numpy()


def _batch_size(device):
    # BF16 inference is sensitive to batch shape. Vary only the queues under
    # host memory pressure, never the batch boundary used for either vote.
    return 6 if device=='cuda' else 1


def predict(stream, net, device, emit=print, seconds=None, batch_size=None):
    # Only frame probabilities are kept for the full piece, never the video.
    # Allocate in chunks so a spurious duration in container metadata cannot
    # force a large reservation. Only the last clip can still be overlapped.
    limit=batch_size or _batch_size(device)
    pending=[]
    parts=[]
    tail=np.zeros((CLIP,1320),np.float32)
    counts=np.zeros(CLIP,np.int32)
    previous=0
    then=time.monotonic()

    def flush():
        nonlocal tail,counts,previous,then
        p,f=_forward(net,[clip for _,clip in pending],device)
        for i,(start,_) in enumerate(pending):
            step=start-previous
            if step:
                parts.append(tail[:step]/counts[:step,None].astype(np.float32))
                tail[:-step]=tail[step:]
                tail[-step:]=0
                counts[:-step]=counts[step:]
                counts[-step:]=0
            tail[:,:352]+=p[i].reshape(CLIP,-1)
            tail[:,352:]+=f[i].reshape(CLIP,-1)
            counts+=1
            previous=start
        pending.clear()
        if time.monotonic()-then>2.5:
            total=f' / {seconds:.0f}' if seconds else ''
            emit(f'PianoLite · 已分析 {(previous+CLIP)/FPS:.1f}{total} 秒画面…')
            then=time.monotonic()
    for start,clip in windows(stream,share=device=='cuda'):
        pending.append((start,clip))
        if len(pending)==limit:
            flush()
    if pending:
        flush()
    parts.append(tail/counts[:,None].astype(np.float32))
    result=np.concatenate(parts)
    if not np.isfinite(result).all():
        raise RuntimeError('视觉模型出现无效分数。')
    return result[:,:352].reshape(-1,4,88),result[:,352:].reshape(-1,88,11)


class WindowCheck:
    """Second temporal context with a different clip boundary. Reuse weights and frames."""
    def __init__(self,net,device):
        self.net,self.device=net,device
        self.frames=deque(maxlen=CLIP)
        self.pending=[]
        self.records=[]
        self.n=0
        self.last=-1
        self.prefix=STRIDE//2
        self.limit=_batch_size(device)

    def add(self,pic):
        if not self.n:
            self.frames.extend([pic]*self.prefix)
            self.n=self.prefix
        self.frames.append(pic)
        self.n+=1
        if self.n>=CLIP and (self.n-CLIP)%STRIDE==0:
            self.queue()

    def queue(self):
        self.last=self.n-CLIP
        clip=tuple(self.frames) if self.device=='cuda' else np.stack(self.frames)
        self.pending.append((self.last,clip))
        if len(self.pending)>=self.limit:
            self.flush()

    def flush(self):
        if not self.pending:
            return
        p,f=_forward(self.net,[c for _,c in self.pending],self.device)
        self.records.extend((i,a,b) for (i,_),a,b in zip(self.pending,p,f))
        self.pending.clear()

    def finish(self,n):
        if self.n<CLIP:
            return (np.zeros((n,4,88),np.float32),np.zeros((n,88,11),np.float32))
        if self.last!=self.n-CLIP:
            self.queue()
        self.flush()
        p=np.zeros((self.n,4,88),np.float32)
        f=np.zeros((self.n,88,11),np.float32)
        weights=np.zeros((self.n,1,1),np.float32)
        for i,a,b in self.records:
            p[i:i+CLIP]+=a
            f[i:i+CLIP]+=b
            weights[i:i+CLIP]+=1
        p/=weights
        f/=weights
        return p[self.prefix:],f[self.prefix:]


def infer(source,cal,device,emit=print,seconds=None,net=None,tracker=None,confirmation=None,projection=None):
    import torch
    if device=='cuda':
        torch.cuda.empty_cache()
    if net is None:
        net=load_model(device)
    parts=[]
    def segment(group,cam):
        valid=[]
        rect=Rectifier(cam)
        check=WindowCheck(net,device) if confirmation is not None else None
        if tracker is not None:
            tracker.reset()
        from .stream import ahead,projected
        def inspect(pic):
            return pic,geometry_fit(pic,rect.limits)['ok']
        def prepared():
            source=(raw for _,raw in group)
            for pic,usable in projected(source,rect,device,inspect,projection):
                valid.append(usable)
                if tracker is not None:
                    tracker.observe(pic,usable)
                yield pic
        def checked(ready):
            # Track and validate in presentation order. Both networks use
            # these exact same pixels, including the original window overlap.
            for pic in ready:
                if check:
                    check.add(pic)
                yield pic
            for _ in range(CLIP-len(valid)):
                yield np.zeros((144,800),np.uint8)
        with ahead(prepared(),limit=4 if memory_tight(896) else 48) as ready:
            probs,fingers=predict(checked(ready),net,device,emit,seconds)
        n=len(valid)
        if check:
            confirmation.append(check.finish(n))
        bad=~np.asarray(valid)
        if cal.get('segments') or cal.get('hand_ranges_s'):
            bad[0]=bad[-1]=True
        ok=(np.convolve(np.pad(bad,5),np.ones(11,np.int32),mode='valid')==0)
        if n<CLIP:
            ok[:]=False
        keys=np.arange(21,109)
        lo,hi=rect.limits or (21,108)
        good=ok[:,None]&((lo<=keys)&(keys<=hi))[None,:]
        return probs[:n],fingers[:n],good
    def camera(pair):
        t=pair[0]/FPS
        if not in_hand_range(cal.get('hand_ranges_s'),t):
            return None
        return camera_at(cal,t).get('start_s',0)
    with frames(source,(cal['width'],cal['height'])) as raw:
        for start,group in groupby(enumerate(raw),key=camera):
            if start is None:
                # Preserve the global frame index. No network, optical flow or
                # fingertip observation may bridge a score-only interlude.
                n=0
                for _ in group:
                    n+=1
                    if tracker is not None:
                        tracker.observe(None,False)
                empty=(np.zeros((n,4,88),np.float32),np.zeros((n,88,11),np.float32))
                if confirmation is not None:
                    confirmation.append(empty)
                parts.append((*empty,np.zeros((n,88),bool)))
                if projection is not None:
                    projection['skipped_frames']=projection.get('skipped_frames',0)+n
                continue
            cam=camera_at(cal,start)
            if cal.get('segments'):
                emit(f'处理机位区间 · 从 {start:.1f} 秒开始…')
            parts.append(segment(group,cam))
    if not parts:
        raise Unusable('没有可用的视频画面。')
    if len(parts)==1:
        return parts[0]
    return tuple(np.concatenate(a) for a in zip(*parts))


def valid_ranges(good):
    good=np.asarray(good)
    if good.ndim==2:
        good=good.any(axis=1)
    edges=np.flatnonzero(np.diff(np.r_[0,np.asarray(good,int),0]))
    return [[int(a)/FPS,int(b)/FPS] for a,b in edges.reshape(-1,2)]


def evidence(p):
    """Keep background in the competition. L/R and individual fingers differ."""
    top=int(np.argmax(p[1:]))+1
    left,right=float(p[1:6].sum()),float(p[6:].sum())
    return dict(finger=top,hand=(top-1)//5,finger_in_hand=(top-1)%5+1,
                finger_prob=round(float(p[top]),5),background=round(float(p[0]),5),
                runner_up=round(float(np.partition(p[1:],-2)[-2]),5),
                left=round(left,5),right=round(right,5))


def decode(probs,fingers,good):
    from pianolite.decode import decode_notes
    if good.ndim==2:
        probs=probs.copy()
        probs[:,:3,:]*=good[:,None,:]
    it,pitches,vel,decided=decode_notes(probs,THRESHOLD,0,FPS,THRESHOLD)
    out=[]
    for j in np.lexsort((pitches,it[:,0])):
        pitch=int(pitches[j])
        a,b=map(float,it[j])
        k=pitch-21
        t=round(a*FPS)
        end=round(b*FPS)
        visible=good if good.ndim==1 else good[:,k]
        if t>=len(visible) or not visible[t]:
            continue
        out.append(dict(id=len(out),onset_s=a,offset_s=b,midi=pitch,
                        velocity=round(float(vel[j]),1),**evidence(fingers[t,k]),
                        onset_prob=round(float(probs[t,0,k]),5),visible=True,
                        release_seen=bool(decided[j] and end<len(visible) and visible[t:end+1].all())))
    return out


def write_csv(path,rows):
    columns=['id','onset_s','offset_s','midi','velocity','finger','hand','finger_in_hand',
             'finger_prob','background','runner_up','left','right','onset_prob','visible','release_seen']
    with path.open('w',newline='',encoding='utf-8-sig') as fp:
        writer=csv.DictWriter(fp,fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
