"""Reassemble only the visible music. Full frames never leave this iterator."""
from dataclasses import dataclass
from pathlib import Path
import cv2
import numpy as np

from .detect import systems, columns, bounds


@dataclass
class Crop:
    image: np.ndarray
    ink: np.ndarray
    row: object
    box: list
    x: int
    y: int
    cursor: int | None
    stamp: float
    column: int
    order: int
    cut: str = ''


def _groups(mask):
    ix = np.flatnonzero(mask)
    if not len(ix):
        return []
    return [(int(r[0]), int(r[-1])+1) for r in np.split(ix,np.flatnonzero(np.diff(ix)>1)+1)]


def _feature(pic, space):
    # Remove the static horizontal rules from registration. Their periodic
    # pattern alone says nothing about whether two bars contain the same music.
    return cv2.morphologyEx(pic, cv2.MORPH_BLACKHAT, np.ones((1, max(5,round(3*space))|1),np.uint8))


def _crop(frame, page, row, t, col, order):
    h,w=frame.shape[:2]
    x,y,z,b=bounds(row,page,w,h)
    s=row.space
    # Canonical padding stabilises a row as it scrolls in at the bottom and
    # out at the top. White margins never synthesize missing notation.
    mx,my=round(3.6*s),round(5.5*s)
    before=x-row.left+mx,y-row.top+my
    pic=frame[y:b,x:z]
    if row.dark:pic=255-pic
    gray=cv2.cvtColor(pic,cv2.COLOR_BGR2GRAY)
    blue,green,red=cv2.split(pic)
    chroma=cv2.subtract(cv2.max(cv2.max(red,green),blue),cv2.min(cv2.min(red,green),blue))
    runs=_groups((chroma>38).mean(axis=0)>.38)
    bars=[(a,r) for a,r in runs if r-a<=max(s*2.8,8)]
    cursor=None
    if len(bars)==1:
        a,r=bars[0]
        cursor=(a+r)//2+before[0]
        # Keep dark noteheads intact underneath translucent coloured cursors.
        gray[:,a:r]=np.max(pic[:,a:r],axis=2)
    white=int(np.percentile(gray[::4,::3],88))
    if 130<white<241:
        gray=cv2.convertScaleAbs(gray,alpha=255/white)
    image=np.full((row.bottom-row.top+2*my,row.width+2*mx),255,np.uint8)
    a,b=before
    image[b:b+gray.shape[0], a:a+gray.shape[1]]=gray
    # Do not include overlays from the other panels or borders of a dark player.
    for ix in range(mx):
        if (image[:,ix]<80).mean()>.75:image[:,:ix+1]=255
        if (image[:,-ix-1]<80).mean()>.75:image[:,-ix-1:]=255
    box=[round(k/v,6) for k,v in zip((x,y,z,y+gray.shape[0]),(w,h,w,h))]
    cut=''
    # A staff can have all five rules on screen but lose ledger notes. Require
    # several strokes reaching a close screen edge, not a narrow margin alone.
    for distance,edge,side in ((row.top,gray[:2],'上'),(h-row.bottom,gray[-2:],'下')):
        if distance<1.65*s and (edge<160).any(axis=0).sum()>max(5,.5*s):
            cut=side+'方音符被画面边缘截断'
            break
    return Crop(image,_feature(image,s),row,box,mx,my,cursor,float(t),col,order,cut)


def observe(t, frame, page_rows=None):
    if page_rows is None:page_rows=columns(systems(frame))
    for col,page in enumerate(page_rows):
        for i,row in enumerate(page):
            yield _crop(frame,page,row,t,col,i)


class _Layout:
    """Short-lived geometry only. Re-read notes and cursor pixels every sample."""
    def __init__(self):
        self.pages=None
        self.scans=0

    def at(self,t,frame):
        h,w=frame.shape[:2]
        thumb=cv2.resize(frame,(max(1,w//3),max(1,h//3)),interpolation=cv2.INTER_LINEAR)
        thumb=cv2.cvtColor(thumb,cv2.COLOR_BGR2GRAY)
        if self.pages and self.shape==(h,w) and 0<=t-self.stamp<2:
            diff=cv2.absdiff(thumb,self.thumb)
            if cv2.countNonZero(cv2.threshold(diff,32,255,cv2.THRESH_BINARY)[1])<.003*diff.size:
                return self.pages
        self.pages=columns(systems(frame))
        self.stamp,self.shape,self.thumb=t,(h,w),thumb
        self.scans+=1
        return self.pages


def _unchanged(previous,crop):
    """Match a stable slot without searching all other rows for translations."""
    if (previous.column!=crop.column or previous.order!=crop.order or previous.box!=crop.box
            or previous.row.staves!=crop.row.staves or previous.ink.shape!=crop.ink.shape):
        return False
    diff=cv2.absdiff(previous.ink,crop.ink)
    s=crop.row.space
    pad=round(1.8*s)
    for shot in (previous,crop):
        if shot.cursor is not None:
            diff[:,max(0,shot.cursor-pad):shot.cursor+pad]=0
    return cv2.countNonZero(cv2.threshold(diff,64,255,cv2.THRESH_BINARY)[1])<max(5,.41*s*s)


def _match(previous, crop):
    """Map the new crop to a previous crop, including a horizontal scroll."""
    if previous.row.staves!=crop.row.staves or not previous.row.aligned(crop.row):
        return None
    old,new=previous.ink,crop.ink
    h,w=old.shape
    if abs(h-new.shape[0])>max(3,previous.row.space*.65) or abs(w-new.shape[1])>max(6,w*.18):
        return None
    pad=min(4,max(1,round(crop.row.space*.44)))
    # Normalise a one-pixel change in the detected rectangle, without stretching
    # the notation. The two margins may be incomplete near a page transition.
    left,right=round(w*.3),round(w*.78)
    top=crop.y//2
    part=new[top:-top,left:right]
    if not part.size or part.max()<42 or min(old.shape)<min(part.shape):
        return None
    _,quality,_,point=cv2.minMaxLoc(cv2.matchTemplate(old,part,cv2.TM_CCOEFF_NORMED))
    dx,dy=point[0]-left,point[1]-top
    if abs(dy)>pad or quality<.67:
        return None
    # A single repeated motif must not join unrelated pages. Recheck the
    # overlap outside the centre, excluding any fixed clef at the left edge.
    x=max(round(.11*w),-dx+round(.11*w))
    r=min(w-dx,new.shape[1])-pad
    a,b=max(top,top-dy),min(h-dy,new.shape[0])-top
    if r-x<w*.42 or b-a<h*.35:
        return None
    v=old[a+dy:b+dy,x+dx:r+dx]
    u=new[a:b,x:r]
    corr=float(cv2.matchTemplate(v,u,cv2.TM_CCORR_NORMED)[0,0])
    if corr<.79:
        return None
    return (.55*corr+.45*quality),dx,dy


def _fragment(single, pair, height):
    """The top/bottom edge of a scroll can expose only half of a grand staff."""
    if (single.row.staves!=1 or pair.row.staves!=2 or not single.row.aligned(pair.row)
            or single.column!=pair.column):
        return False
    s=single.row.space
    if min(single.row.top,height-single.row.bottom)>16*s:
        return False
    # Compare the actual notes of that half, never the five rules themselves.
    y=single.y
    pad=round(s)
    left=single.x+pad
    right=single.image.shape[1]-left
    template=single.ink[y-pad:y+round(s*5),left:right]
    if not template.size or template.mean()<1:return False
    for y in (pair.y,pair.y+pair.row.bottom-pair.row.top-round(4*s)):
        search=pair.ink[max(0,y-pad-3):y+round(s*5)+3]
        if min(a-b for a,b in zip(search.shape,template.shape))<0:continue
        if cv2.minMaxLoc(cv2.matchTemplate(search,template,cv2.TM_CCORR_NORMED))[1]>.92:
            return True
    return False


def barlines(image, top, bottom, space):
    """X of continuous vertical strokes through both staves."""
    band=image[max(0,top):min(len(image),bottom+1)]
    if not band.size:return []
    raw=_groups((band<184).mean(axis=0)>.89)
    return [(a+b)//2 for a,b in raw if b-a<=max(4,space*.52)]


def _header(previous, crop, dx):
    # A fixed clef/key column has ink that stays still while the neighbouring
    # notes move. Only reuse a prefix when both properties are observed.
    if dx < max(4,crop.row.space) or previous.ink.shape!=crop.ink.shape:
        return 0
    w=crop.ink.shape[1]
    step=max(3,round(crop.row.space*1.5))
    boundary=0
    for x in range(crop.x,round(.23*w)-step,step):
        a=previous.ink[:,x:x+step]
        b=crop.ink[:,x:x+step]
        if max(a.mean(),b.mean())<2:continue
        if cv2.matchTemplate(a,b,cv2.TM_CCORR_NORMED)[0,0]<.87:break
        boundary=x+step
    return boundary if boundary>crop.x+2*step else 0


def _stamp(t):
    return round(float(t),5)


class Track:
    def __init__(self,key,first,work):
        self.key=key
        self.work=work
        self.ref=self.last=first
        self.start=self.end=first.stamp
        self.canvas=first.image.copy()
        self.offset=self.origin=self.dy=self.prefix=0
        self.count=1
        self.peak=0
        self.fragment=False
        self.rows=[]
        self.times=[]
        self.unclear=np.zeros(self.canvas.shape[1],bool)
        self._mark(first,0)
        self._log(first)

    def _mark(self,shot,x):
        if shot.cursor is not None:
            margin=round(1.6*shot.row.space)
            k=x+shot.cursor
            self.unclear[max(0,k-margin):k+margin]=True

    def _log(self,shot):
        start=self.offset
        self.times.append((_stamp(shot.stamp),start,
                           start+shot.cursor if shot.cursor is not None else None,shot.box))

    def add(self,shot,dx,dy):
        self.count+=1
        self.end=shot.stamp
        if dx > 2:
            self.prefix=max(self.prefix,_header(self.last,shot,dx))
        self.offset+=dx
        self.dy+=dy
        # Last frame relative to the mosaic, not the previous screen edge.
        x=self.offset-self.origin
        w=self.canvas.shape[1]
        clip=max(0,-x,self.prefix)
        src=shot.image
        needed=x+src.shape[1]
        if needed>w:
            self.canvas=cv2.copyMakeBorder(self.canvas,0,0,0,needed-w,cv2.BORDER_CONSTANT,value=255)
            self.unclear=np.pad(self.unclear,(0,needed-w))
        h=self.canvas.shape[0]
        a,b=max(0,-self.dy),min(h-self.dy,src.shape[0])
        # Restore actual unobscured pixels in preference to colour filtering.
        repair=np.zeros(src.shape[1],bool)
        if x+clip<w:
            n=min(w-x,src.shape[1])
            repair[clip:n]=self.unclear[x+clip:x+n]
            if shot.cursor is not None:
                m=round(1.6*shot.row.space)
                repair[max(0,shot.cursor-m):shot.cursor+m]=False
        if needed>w:
            # Choose a seam within the overlap. The right edge of the previous
            # frame may be faded or clipped in a scrolling score.
            # The crop is padded on both sides to a common size. Its last
            # 3.6 spaces can be synthetic white, never a usable overlap.
            seam=max(clip,w-x-self.last.x-round(shot.row.space*1.5))
            repair[seam:]=True
        pos=np.flatnonzero(repair)
        if len(pos) and a<b:
            self.canvas[a+self.dy:b+self.dy,pos+x]=src[a:b,pos]
            self.unclear[pos+x]=False
            if needed>w:self._mark(shot,x)
        if not self.peak and not x and not self.dy and self.canvas.shape==src.shape:
            # A row entering vertically may have blank padding in the first
            # observation. Prefer a fully visible capture for those margins.
            if self.ref.box[3]==1 and shot.box[3]<1:
                self.canvas[-shot.y:]=src[-shot.y:]
                self.ref=shot
            elif self.ref.box[1]==0 and shot.box[1]>0:
                self.canvas[:shot.y]=src[:shot.y]
                self.ref=shot
        self.peak=max(self.peak,self.offset)
        self._log(shot)
        self.last=shot
        if self.canvas.shape[1]>max(2*src.shape[1],210*shot.row.space):
            self._flush(False)

    def _store(self,image,actual_start,actual_end,prefix=0,clipped=False):
        row=self.ref.row
        i=len(self.rows)
        name=f's{self.key:05}-{i:03}.png'
        ok,encoded=cv2.imencode('.png',image,[cv2.IMWRITE_PNG_COMPRESSION,2])
        if not ok:raise OSError('无法暂存谱行。')
        (self.work/name).write_bytes(encoded.tobytes())
        y=self.ref.y
        bottom=y+row.bottom-row.top
        bars=[]
        for x in barlines(image,y,bottom,row.space):
            # A repeated clef header and a double bar both bound only one
            # measure. Preserve the pixels, count the boundary just once.
            if bars and (x-bars[-1]<1.45*row.space or (prefix and x<=prefix+row.space)):
                bars[-1]=x
            else:bars.append(x)
        cursors=[]
        visible=[]
        positions=[]
        for t,x,k,box in self.times:
            if actual_start<x+self.ref.image.shape[1] and x<actual_end:
                visible.append(t)
                if (not positions or abs(x-positions[-1][1]-actual_start)>=row.space
                        or max(abs(a-b) for a,b in zip(box,positions[-1][2]))>.009):
                    positions.append([t,x-actual_start,box])
            if k is not None and actual_start<=k<actual_end:
                cursors.append([t,round((k-actual_start+prefix)/image.shape[1],5)])
        if len(cursors)<2 or max(p[1] for p in cursors)-min(p[1] for p in cursors)<.015:
            cursors=[]
        self.rows.append(dict(file=name,segment=self.key,piece=i,box=self.ref.box,
                              start_s=min(visible,default=_stamp(self.start)),
                              end_s=max(visible,default=_stamp(self.end)),
                              space=round(row.space,4),staves=row.staves,top=y,bottom=bottom,
                              left=self.ref.x if not i or prefix else 0,
                              right=image.shape[1]-(self.ref.x if actual_end>=self.peak+self.ref.image.shape[1] else 0),
                              scroll=self.peak>row.space*1.5,header=bool(prefix),edge=clipped,
                              cursors=cursors,bars=bars,frames=self.count,
                              positions=positions if len(positions)>1 else [],cut=self.ref.cut))

    def _flush(self,final):
        r=self.ref.row
        u=r.space
        # Split a long panorama at a measured barline, not at a time interval.
        while self.canvas.shape[1]>max(137*u,self.ref.image.shape[1]*1.12):
            y=self.ref.y
            bars=barlines(self.canvas,y,y+r.bottom-r.top,u)
            limit=round(min(119*u,self.canvas.shape[1]-25*u))
            cuts=[k for k in bars if 40*u<k<limit]
            if not cuts:
                if self.canvas.shape[1]<max(265*u,3*self.ref.image.shape[1]):
                    break
                # A discontinuity is exposed in the report, never silently
                # treated as a complete measure.
                cut=limit
            else:
                cut=max(cuts)
            if not final and cut+self.origin>self.offset:break
            self._piece(cut,not bool(cuts))
            self.canvas=self.canvas[:,cut:].copy()
            self.unclear=self.unclear[cut:].copy()
            self.origin+=cut
            self.times=[v for v in self.times if v[1]+self.ref.image.shape[1]>self.origin]
        if final:
            self._piece(self.canvas.shape[1],False)

    def _piece(self,end,clipped):
        image=self.canvas[:,:end]
        prefix=self.prefix if self.origin else 0
        if prefix:image=np.hstack((self.ref.image[:,:prefix],image))
        self._store(image,self.origin,self.origin+end,prefix,clipped)

    def finish(self,allow_single):
        if self.fragment or (self.count==1 and not allow_single):
            return []
        self._flush(True)
        return self.rows


def collect(stream, work, emit=lambda s:None, duration=None):
    """One-to-one matching keeps simultaneous identical staves distinct."""
    active=[]
    rows=[]
    layout=_Layout()
    counter=frames=misses=discarded=fragments=0
    last_print=-1
    for stamp,frame in stream:
        frames+=1
        if duration and int(10*stamp/duration)>last_print:
            last_print=int(10*stamp/duration)
            emit(f'整理画面谱行 · 已检查 {min(100,last_print*10)}%')
        crops=list(observe(stamp,frame,layout.at(stamp,frame)))
        if not crops:misses+=1
        candidates=[]
        used=set()
        assigned=set()
        for j,shot in enumerate(crops):
            for k,tr in enumerate(active):
                if k not in used and _unchanged(tr.last,shot):
                    tr.add(shot,0,0)
                    used.add(k)
                    assigned.add(j)
                    break
        for j,shot in enumerate(crops):
            if j in assigned:continue
            for k,tr in enumerate(active):
                if k in used:continue
                match=_match(tr.last,shot)
                if match:
                    quality,dx,dy=match
                    # Prefer continuity in the same slot when duplicate phrases
                    # occur on the same page. Never merge by pitch or hash.
                    dist=abs(tr.last.row.top-shot.row.top)/frame.shape[0]
                    candidates.append((quality-.08*dist,j,k,dx,dy))
        for _,j,k,dx,dy in sorted(candidates,reverse=True):
            if j in assigned or k in used:continue
            tr=active[k]
            if (dx<-max(5,tr.last.row.space) and tr.offset+dx<0
                    or abs(tr.dy+dy)>tr.last.row.space):continue
            tr.add(crops[j],dx,dy)
            used.add(k)
            assigned.add(j)
        keep=[]
        incoming=[shot for j,shot in enumerate(crops) if j not in assigned]
        for k,tr in enumerate(active):
            if k not in used and any(_fragment(tr.last,shot,frame.shape[0]) for shot in incoming):
                tr.fragment=True
            if k not in used and stamp-tr.end>.79:
                parts=tr.finish(False)
                rows.extend(parts)
                if tr.fragment:fragments+=1
                elif not parts:discarded+=1
            else:keep.append(tr)
        departed=[tr.last for k,tr in enumerate(active) if k not in used]
        active=keep
        for i,crop in enumerate(crops):
            if i not in assigned:
                track=Track(counter,crop,work)
                track.fragment=any(_fragment(crop,old,frame.shape[0]) for old in departed)
                active.append(track)
                counter+=1
        if len(rows)>650 or counter>2000:
            raise ValueError('视频中的谱行变化过多，请按章节分段导入。')
    for tr in active:
        parts=tr.finish(frames<3)
        rows.extend(parts)
        if tr.fragment:fragments+=1
        elif not parts:discarded+=1
    rows.sort(key=lambda r:(r['segment'],r['piece']))
    return rows,dict(samples=frames,layout_scans=layout.scans,unreadable_samples=misses,unstable=discarded,fragments=fragments,
                     strips=len(rows),scrolling=sum(r['scroll'] for r in rows))


def capture(source, scene, work, emit):
    from vision.video import timed_frames
    from engine import executable
    w,h=scene.info['source_size']
    scale=min(1,3200/w,2160/h)
    size=(round(w*scale),round(h*scale))
    with timed_frames(source,size,binary=executable('ffmpeg'),min_interval=.36) as stream:
        return collect(stream,Path(work),emit,scene.info.get('duration_s'))
