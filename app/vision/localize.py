"""Automatic and per-shot keyboard location. No cloud output is a calibration."""
import cv2
import numpy as np

from engine import executable
from .calibration import Unusable,full_keyboard,load_keynet,locate
from .keyboard import geometry_fit
from .partial import proposals,quick_view
from .perspective import rectified
from .video import FPS,Rectifier,frames,preview,in_hand_range


def name(k):
    return ('C','C♯','D','E♭','E','F','F♯','G','A♭','A','B♭','B')[k%12]+str(k//12-1)


def _supported(frame,cal):
    pic=quick_view(frame,cal)
    return geometry_fit(pic,cal.get('visible_midi'))['ok']


def _representatives(options):
    # Different octave placements with the same visible grid share a pilot
    # inference. The accepted placement is always re-inferred at full length.
    groups={}
    for i,c in enumerate(options):
        # Candidates suggested by the cloud can point to a separate keyboard.
        # Only share piano-model inference for the very same image strip.
        key=(c.get('reflected',False),c.get('white_range',[21])[0]%12,
             c.get('method'),tuple(c.get('crop',())),c.get('region',0))
        groups.setdefault(key,[]).append(i)
    return groups.values()


def _window_scores(read_window,audio,candidates,net,device,hint):
    from .pianolite import predict,decode
    from fusion.matching import match
    from fusion.alignment import _peak
    scores=np.zeros(len(candidates),float)
    counts=np.zeros(len(candidates),int)
    for ids in _representatives(candidates):
        ix=ids[len(ids)//2]
        ref=candidates[ix]
        rect=Rectifier(ref)
        from .stream import projected
        # Rectify on the fly. A single 8 s pilot can otherwise keep over
        # 1.5 GiB of decoded 4K frames just to compare a few octave choices.
        with read_window() as images:
            pics=list(projected(images,rect,device))
        if len(pics)<FPS:
            return scores,counts
        good=np.array([geometry_fit(pic,rect.limits)['ok'] for pic in pics])
        if good.mean()<.45:
            continue
        probs,fingers=predict(pics,net,device,emit=lambda _:None)
        rows=decode(probs,fingers,good)
        for i in ids:
            cal=candidates[i]
            diff=cal.get('white_range',[21])[0]-ref.get('white_range',[21])[0]
            lo,hi=cal.get('visible_midi',(21,108))
            vv=[dict(v,midi=v['midi']+diff) for v in rows if lo<=v['midi']+diff<=hi]
            try:
                shift,alias=_peak(audio,vv,hint)
            except Unusable:
                continue
            pairs=match(audio,vv,shift,limit=.075)
            if len({a['midi'] for a,v,r in pairs})<3:
                continue
            # Count distinct physical attacks, penalizing loose temporal fits.
            counts[i]=len(pairs)
            scores[i]=sum(max(0.,1-(r/.08)**2) for a,v,r in pairs)*(1-.12*alias)
    return scores,counts


class Localizer:
    def __init__(self,source,seconds=None,*,audio=None,device='cpu',hint=None,cloud=None,
                 emit=lambda _:None,hand_ranges=None):
        self.src=source
        self.hand_ranges=hand_ranges
        self.seconds=max(1.,float(seconds or 30))
        self.audio=audio
        self.hint=hint
        self.device=device
        self.cloud=cloud
        self.emit=emit
        self.binary=executable('ffmpeg')
        self.model=load_keynet()
        self.net=None
        self.rejections=[]
        cv2.setNumThreads(1)

    def samples(self,times):
        from .stream import ordered
        result=[]
        def read(t):
            try:
                return t,preview(self.src,t,self.binary)
            except ValueError:
                return t,None
        slots=dict.fromkeys(round(float(x),3) for x in times if in_hand_range(self.hand_ranges,x))
        for t,f in ordered(slots,read,3,3):
            if f is None or (result and f.shape!=result[0][1].shape):
                continue
            result.append((t,f))
        return result

    def choose(self,options,start=0,end=None):
        if not options:
            raise Unusable('未检测到可核验的键盘。')
        if not self.audio:
            if len(options)>1:
                raise Unusable('有多个可能的键位。开始扒谱后将用演奏 MIDI 自动核对。')
            return options[0]
        end=end or self.seconds
        time_hint=self.hint or 0.
        times=[a['onset_s']+time_hint for a in self.audio
               if start<=a['onset_s']+time_hint<end]
        if len(times)<10 or end-start<4:
            if len(options)==1:
                return options[0]
            raise Unusable('有效击键或可见时长不足，无法区分可能的键位。')
        from .pianolite import load_model
        if self.net is None:
            self.net=load_model(self.device)
        duration=min(8. if len(times)<(end-start)*2.4 else 5.,(end-start)*.38)
        # Use non-overlapping partitions for selection and confirmation.
        split=min(end-duration,max(start+duration,times[len(times)//2]))
        votes=[]
        matches=[]
        winners=[]
        self.emit(f'核对 {len(options)} 种键位与方向，分别检查两段演奏…')
        def locations():
            chosen=[]
            for l,r in [(start,split),(split,end)]:
                mid=[t for t in times if l<=t<r]
                if not mid:
                    continue
                center=mid[len(mid)//2]
                pos=round(max(l,min(center-duration*.5,r-duration))*FPS)/FPS
                chosen.append(pos)
                yield pos
            if len(options)==1 or len(winners)>=2:
                return
            # A slow passage or a rest can make the first pilot inconclusive.
            # Seek up to two other independent windows with a variety of pitches.
            from bisect import bisect_left
            notes=[a['midi'] for a in self.audio if start<=a['onset_s']+time_hint<end]
            for _ in range(2):
                segments=[]
                for t in times:
                    pos=round(max(start,min(t-.25,end-duration))*FPS)/FPS
                    if any(abs(p-pos)<duration for p in chosen):
                        continue
                    a=bisect_left(times,pos)
                    b=bisect_left(times,pos+duration)
                    if b-a>=5:
                        segments.append((len(set(notes[a:b])),b-a,pos))
                if not segments or len(winners)>=2:
                    break
                pos=max(segments)[2]
                chosen.append(pos)
                self.emit('当前片段可核对的击键较少，改用另一段演奏确认键位…')
                yield pos

        for pos in locations():
            def read_window():
                return frames(self.src,(options[0]['width'],options[0]['height']),binary=self.binary,
                              start=pos,limit=int(duration*FPS))
            aa=[dict(a,onset_s=a['onset_s']-pos) for a in self.audio
                if -3.1<=a['onset_s']+time_hint-pos<=duration+3.1]
            scores,counts=_window_scores(read_window,aa,options,self.net,self.device,self.hint)
            i=int(np.argmax(scores))
            if counts[i]>=4:
                votes.append(scores)
                matches.append(counts)
                winners.append(i)
        if len(options)==1:
            idx=0  # final independent alignment still mandatory for every label
        else:
            if len(votes)<2 or len(set(winners))!=1:
                raise Unusable('不同片段的八度或方向不一致，已跳过不确定的画面。')
            total=np.sum(votes,axis=0)
            idx=int(total.argmax())
            other=np.partition(total,-2)[-2]
            if total[idx]<max(7.,other*1.28):
                raise Unusable('多个键盘位置与 MIDI 同样接近，未加入不确定的指法。')
        cal=options[idx]
        cal['pilot']=dict(layouts=len(options),matched=[int(x[idx]) for x in matches],
                          selected=idx,other_counts=[[int(y) for y in x] for x in matches])
        return cal

    def _geometry(self, sample, box=None):
        for detector in (proposals, rectified):
            try:
                return detector(self.model, sample, box)
            except Unusable as exc:
                self.rejections.append(dict(check=detector.__name__, why=str(exc),
                                            region=list(box) if box else None,
                                            time=round(sample[0][0], 3)))
                del self.rejections[:-15]
        return []

    def _tilted_box(self,sample,box,roll):
        """A rough cloud angle can seed a search, never replace a measured geometry."""
        if abs(roll)<1 or abs(roll)>22:
            return []
        h,w=sample[0][1].shape[:2]
        l,t,r,b=box
        mat=cv2.getRotationMatrix2D(((l+r)*.5,(t+b)*.5),roll,1.)
        corrected=[(at,cv2.warpAffine(img,mat,(w,h))) for at,img in sample]
        options=self._in_box(corrected,box)
        inverse=cv2.invertAffineTransform(mat)
        kept=[]
        for cal in options:
            pts=cv2.transform(np.float32([cal['corners']]),inverse)[0]
            if not np.isfinite(pts).all() or not cv2.isContourConvex(pts):
                continue
            raw=dict(cal,corners=pts.tolist(),region_roll=round(roll,2))
            checks=sum(_supported(img,raw) for _,img in sample)
            if checks>=max(2,len(sample)*.4):
                kept.append(raw)
        return kept

    def _in_box(self,sample,box):
        """Re-run the local detectors on raw pixels within an approximate cloud ROI."""
        left,top,right,bottom=box
        if right-left<400 or bottom-top<65:
            return []
        for t,frame in sample[:3]:
            isolated=np.zeros_like(frame)
            isolated[top:bottom,left:right]=frame[top:bottom,left:right]
            try:
                cal=locate(self.model,isolated)
                if _supported(isolated,cal) and _supported(frame,cal):
                    cal['preview_s']=t
                    return [cal]
            except Unusable:
                pass
        h,w=sample[0][1].shape[:2]
        for pad in [0,.23,-.09]:
            r=round(pad*(bottom-top))
            trial=(max(0,left-max(r,0)),max(0,top-r),min(w,right+max(r,0)),min(h,bottom+r))
            options=self._geometry(sample,trial)
            if options:
                return options
        if right-left<w*.92:return []
        masked=[]
        for t,frame in sample:
            isolated=np.zeros_like(frame)
            isolated[top:bottom,left:right]=frame[top:bottom,left:right]
            masked.append((t,isolated))
        return self._geometry(masked)

    def select(self,sample,options,start=0,end=None):
        if self.cloud and self.cloud.active:
            boxes=self.cloud.regions(sample,options)
            for i,box in enumerate(boxes):
                def same_height(cal):
                    pts=np.asarray(cal['corners'])
                    y=pts[:,1].mean()
                    return box[1]<=y<=box[3]
                if any(same_height(c) for c in options):
                    # Existing geometry is more precise than the returned rectangle.
                    self.cloud.summary['region_confirmed']=True
                    continue
                extra=self._in_box(sample,box)
                if not extra and getattr(self.cloud,'roll',0.):
                    extra=self._tilted_box(sample,box,self.cloud.roll)
                if not extra or not same_height(extra[0]):
                    continue
                for c in extra:c['region']=i+1
                options=options+extra
        if not options:
            why=next((q['why'] for q in self.rejections if q['check']=='proposals'),'当前画面不足以核对琴键。')
            raise Unusable('键盘定位未通过。'+why)
        # A lone local geometry has no octave or direction competitor. The
        # two pilot windows could never change this choice. The full visual
        # inference, per-note synchronization checks and hand gates still run.
        if len(options)==1 and not options[0].get('region'):
            return options[0]
        cal=self.choose(options,start,end)
        if cal.get('region') and self.cloud:
            self.cloud.summary['region_validated']=True
            self.emit('云端提示的区域已通过本地琴键排列检查，继续核对全段音画。')
        return cal

    def partial(self,sample,start=0,end=None):
        options=self._geometry(sample)
        cal=self.select(sample,options,start,end)
        if cal.get('perspective'):
            self.emit(f"已沿 {cal['perspective']['tracks']} 个黑键校正透视。")
        low,high=cal.get('white_range',(21,108))
        self.emit(f"自动定位 · 约 {cal.get('white_count',52)} 个白键 · {name(low)} 到 {name(high)}"
                  +(' · 已镜像校正' if cal.get('reflected') else ''))
        return cal

    def resolve(self):
        try:
            cal,pic=full_keyboard(self.src,seconds=self.seconds,model=self.model,binary=self.binary,
                                  hand_ranges=self.hand_ranges)
            if self.cloud and self.cloud.active:
                sample=self.samples([cal.get('preview_s',0)])
                if sample:
                    cal=self.select(sample,[cal])
                    pic=Rectifier(cal)(sample[0][1])
            self.emit('已自动定位键盘。')
        except Unusable:
            self.emit('正在从画面内的白键缝和黑键排列定位局部键盘…')
            length=self.seconds
            times=[0,min(4,length*.1),min(14,length*.25),length*.24,length*.40,
                   length*.52,length*.81,length*.94]
            if self.hand_ranges:
                times.extend((a+b)/2 for a,b in self.hand_ranges[:6])
            sample=self.samples(times)
            if not sample:
                raise Unusable('未能解码视频画面。')
            try:
                cal=self.partial(sample)
            except Unusable as first:
                if not self.audio or length<9: raise
                # A title screen or a second camera can dominate the sparse sample.
                # Probe time-separated passages with active performance and varied pitch.
                from collections import defaultdict
                bins=defaultdict(list)
                for a in self.audio:
                    t=a['onset_s']+(self.hint or 0.)
                    if 0<=t<length:bins[int(t//6)].append(a['midi'])
                selected=[]
                rescued=False
                for idx,notes in sorted(bins.items(), key=lambda kv:len(set(kv[1]))*3+len(kv[1]), reverse=True):
                    if len(selected)>=3:break
                    if len(notes)<8 or any(abs(idx-i)<2 for i in selected): continue
                    selected.append(idx)
                    start=idx*6.
                    group=self.samples([start+i for i in (.15,1.2,2.6,4.1,5.2) if start+i<length])
                    if len(group)<2:continue
                    self.emit(f'切换到 {start:.0f} 秒附近的演奏片段重新定位…')
                    options=self._geometry(group)
                    if not options:continue
                    try:
                        cal=self.choose(options,max(0,start-2),min(length,start+9))
                        sample=group
                        rescued=True
                        break
                    except Unusable:continue
                else:
                    raise first
                if not rescued:
                    raise first
            t,frame=min(sample,key=lambda pair:abs(pair[0]-cal['preview_s']))
            pic=Rectifier(cal)(frame)
            del sample
        if self.audio and self.seconds>=5:
            self.track(cal)
        return cal,pic

    def track(self,initial):
        """Find persistent camera changes cheaply. Validate each raw frame again later."""
        self.emit('检查演奏期间的机位变化与画面覆盖…')
        w,h=initial['width'],initial['height']
        size=(min(w,960),max(2,round(h*min(w,960)/w)))
        known=[dict(initial)]
        current=known[0]
        segments=[dict(current,start_s=0.)]
        misses=0
        retry=0.
        with frames(self.src,size,binary=self.binary,fps=2) as stream:
            for i,img in enumerate(stream):
                t=i*.5
                if not in_hand_range(self.hand_ranges,t):
                    misses=0
                    continue
                if _supported(img,current):
                    misses=0
                    retry=t
                    continue
                misses+=1
                if misses<3 or t<retry or t>=self.seconds-.5:
                    continue
                start=max(0.,t-(misses-1)*.5)
                retry=t+6
                new=next((c for c in known if c is not current and _supported(img,c)),None)
                if new is None:
                    sample=self.samples([t,t+.5,t+1.3,t+2.2])
                    if not sample:
                        continue
                    try:
                        new=locate(self.model,sample[0][1])
                        if not all(_supported(f,new) for _,f in sample[:2]):
                            raise Unusable()
                        new['preview_s']=t
                        if self.cloud and self.cloud.active:
                            new=self.select(sample,[new],start,min(start+12,self.seconds))
                    except ValueError:
                        try:
                            new=self.partial(sample,start,min(start+12,self.seconds))
                        except Unusable:
                            continue
                    if not _supported(img,new):
                        continue
                    known.append(new)
                self.emit(f'已定位新机位 · {start:.1f} 秒')
                current=new
                if segments[-1]['start_s']==start:
                    segments.pop()
                segments.append(dict(new,start_s=start))
                misses=0
        if len(segments)>1 or current is not known[0]:
            initial['segments']=segments
