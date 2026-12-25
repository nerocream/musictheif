"""Recover a clipped keyboard from the *interior* KeyNet features.

Only geometry lives here. Ambiguous octaves and directions are resolved later
with independent visual attacks and an unquantized performance.
"""
from collections import defaultdict
import cv2
import numpy as np
from scipy.signal import find_peaks

from .calibration import heatmaps,Unusable,_boundary
from .keyboard import WHITE,geometry_fit

def _line(layer,w,h):
    # Fit the dominant row, with a slope when supported on both sides.
    peaks=(layer==cv2.dilate(layer,np.ones((3,3),np.uint8)))&(layer>.15)
    y,x=np.nonzero(peaks)
    if len(x)<6:
        raise Unusable('画面中可用的琴键特征不足。')
    scores=layer[y,x]
    xx=(x+.5)/layer.shape[1]
    yy=(y+.5)/layer.shape[0]
    # Bounded Hough search, robust to reflections, subtitles and moving hands.
    slopes=np.linspace(-.3,.3,49)
    bx=np.rint((yy[None]-(xx-.5)*slopes[:,None]+.2)*layer.shape[0]).astype(int)
    votes=np.zeros((len(slopes),2*layer.shape[0]+1))
    np.add.at(votes,(np.arange(len(slopes))[:,None],bx),scores**2)
    smooth=cv2.GaussianBlur(votes,(5,1),.95)
    a,b=np.unravel_index(smooth.argmax(),smooth.shape)
    s,m=slopes[a],b/layer.shape[0]-.2
    for tol in (2.7,1.8):
        fit=np.abs(yy-m-(xx-.5)*s)<tol/layer.shape[0]
        if fit.sum()<5 or np.ptp(xx[fit])<.29:
            raise Unusable('可见琴键跨度不足。')
        s,m=np.polyfit(xx[fit]-.5,yy[fit],1,w=scores[fit])
    return np.array([m-s/2,m+s/2])*h


def band(model,frame):
    h,w=frame.shape[:2]
    heat,p=heatmaps(model,frame,256,256)
    if p<.49:
        raise Unusable('未检测到可靠的琴键区域。')
    back,front=(_line(heat[i],w,h) for i in (9,4))
    height=front-back
    if (np.min(abs(height))<36 or height.prod()<=0 or
            np.max(abs(height))/np.min(abs(height))>1.55 or
            not 1.8<w/np.mean(abs(height))<16):
        raise Unusable('琴键带过小或透视变化过大。')
    return np.array([back,front])


def _group(model,frames):
    found=[]
    for t,frame in frames:
        try:
            found.append((t,frame,band(model,frame)))
        except Unusable:
            pass
    if not found:
        raise Unusable('没有找到稳定的琴键前后沿。')
    def near(base):
        gate=max(8.,abs(np.diff(base[2],axis=0).mean())*.095)
        return [x for x in found if np.max(abs(x[2]-base[2]))<gate]
    group=max((near(i) for i in found),key=len)
    return [(t,f) for t,f,b in group],np.median([x[2] for x in group],axis=0)


def _refine_slopes(frames,edges):
    """A slight slope error can move the outside keys by a whole octave group.

    Estimate each slope on the original pixels before applying a homography.
    Follow the tentative line to avoid selecting a nearby trim or reflection.
    """
    h,w=frames[0][1].shape[:2]
    depth=float(np.mean(edges[1]-edges[0]))
    radius=max(6,round(depth*.13))
    cols=np.arange(w)[None]
    refined=edges.copy()
    for i,(left,right) in enumerate(edges):
        centre=np.rint(np.linspace(left,right,w)).astype(int)
        rows=np.arange(-radius-3,radius+4)[:,None]+centre
        if rows.min()<0 or rows.max()>=h:
            continue
        stack=[cv2.cvtColor(img[rows,cols],cv2.COLOR_BGR2GRAY) for _,img in frames]
        region=np.median(stack,axis=0).astype(np.float32)
        line=_boundary(region,radius+3,1 if i==0 else -1,radius,0,w)
        delta=line-radius-3
        if np.max(np.abs(delta))<radius*.95:
            refined[i]+=delta
    # Avoid small projective warps from quantization in a horizontal shot.
    if max(np.ptp(refined,axis=1))<max(4,depth*.035):
        return np.repeat(edges.mean(axis=1,keepdims=True),2,axis=1)
    lengths=refined[1]-refined[0]
    if lengths.min()<36 or lengths.max()>1.55*lengths.min():
        return edges
    return refined


def _straighten(frames,edges):
    h,w=frames[0][1].shape[:2]
    if edges[1].mean()<edges[0].mean():
        edges=h-1-edges
        frames=[(t,cv2.flip(f,0)) for t,f in frames]
        flipped=True
    else:
        flipped=False
    edges=_refine_slopes(frames,edges)
    left,right=edges.T
    top,bot=edges.mean(1)
    # Remove rotation and converging lines before estimating the white pitch.
    if max(np.ptp(edges,axis=1))<max(4,(bot-top)*.035):
        mat=np.eye(3)
    else:
        src=np.float32([[0,left[0]],[w-1,right[0]],[w-1,right[1]],[0,left[1]]])
        dst=np.float32([[0,top],[w-1,top],[w-1,bot],[0,bot]])
        mat=cv2.getPerspectiveTransform(src,dst)
        frames=[(t,cv2.warpPerspective(f,mat,(w,h))) for t,f in frames]
    inv=np.linalg.inv(mat)
    if flipped:
        inv=np.array([[1.,0,0],[0,-1,h-1],[0,0,1]])@inv
    return frames,inv,top,bot


def _profile(model,frames,top,bot):
    h,w=frames[0][1].shape[:2]
    a=max(0,round(top-.36*(bot-top)))
    z=min(h,round(bot+.36*(bot-top)))
    if z-a<55:
        raise Unusable('琴键区域太窄。')
    heights=[]
    signals=[]
    images=[]
    for t,f in frames:
        part=f[a:z]
        heat,pres=heatmaps(model,part,768,160)
        if pres<.45:
            continue
        y1,y2=[(heat[i].mean(1).argmax()+.5)*(z-a)/len(heat[i]) for i in (9,4)]
        if not .63*(bot-top)<y2-y1<1.4*(bot-top):
            continue
        yy=round(y2/(z-a)*heat.shape[1])
        signals.append(heat[4,max(0,yy-4):yy+5].max(0))
        heights.append((y1,y2))
        images.append(cv2.cvtColor(part,cv2.COLOR_BGR2GRAY))
    if not images:
        raise Unusable('未找到足够的白键缝。')
    im=np.median(np.stack(images),axis=0).astype(np.float32)
    b0,y0=np.median(heights,axis=0)
    grad=im[2:].mean(1)-im[:-2].mean(1)
    def edge(val,sign):
        r=max(3,round(.04*(y0-b0)))
        lo=max(0,round(val)-r)
        return lo+int(np.argmax(grad[lo:round(val)+r+1]*sign))+1
    b,y=edge(b0,1),edge(y0,-1)
    d=y-b
    sig=np.mean(signals,axis=0)
    # Peaks in pixels and peaks in the model have complementary failure modes.
    front=im[int(y-d*.26):int(y-d*.07)].mean(0)
    black=np.median(im[int(b+d*.12):int(b+d*.43)],0)
    return b+a,y+a,sig,front,black


def _grid(sig,front,height):
    w=len(front)
    guess=max(8.,height/6.35)
    peaks=find_peaks(sig,height=max(.115,min(.2,np.quantile(sig,.92)*.48)),
                     distance=max(3,round(.62*guess*len(sig)/w)))[0]
    x=(peaks+.5)*w/len(sig)
    if len(x)<10:
        raise Unusable('琴键缝数量不足。')
    diff=np.diff(x)
    use=diff[(diff>guess*.55)&(diff<guess*1.65)]
    if len(use)<7:
        raise Unusable('相邻琴键间距不一致。')
    pitch=np.median(use)
    # Refine with dark gaps on the unscaled video, avoiding moving shadows.
    ref=[]
    for v in x:
        lo=max(0,round(v-.3*pitch))
        ref.append(lo+np.argmin(front[lo:round(v+.3*pitch)]))
    ref=np.array(ref,float)
    # Robustly choose a lattice. Allow missing seams and suppress false peaks.
    grid=np.linspace(pitch*.84,pitch*1.16,241)
    phase=np.exp(2j*np.pi*ref[None,:]/grid[:,None]).mean(1)
    i=int(abs(phase).argmax())
    if abs(phase[i])<.38:
        raise Unusable('琴键间距缺少重复规律。')
    pitch=grid[i]
    bias=np.angle(phase[i])*pitch/(2*np.pi)
    for tol in (.31,.2,.17):
        ids=np.rint((ref-bias)/pitch)
        ok=abs(ref-bias-ids*pitch)<tol*pitch
        if len(np.unique(ids[ok]))<9 or np.ptp(ref[ok])<w*.51:
            raise Unusable('白键特征分布不足。')
        pitch,bias=np.polyfit(ids[ok],ref[ok],1)
    origin=(bias+pitch/2)%pitch-pitch/2
    count=round((w-origin)/pitch)
    if not 17<=count<=52 or not 3.0<height/pitch<11.3:
        raise Unusable('可见琴键过少或键盘比例异常。')
    return float(pitch),float(origin),int(count),int(ok.sum())


def _black_pattern(profile,origin,pitch,count):
    def level(x):
        lo=max(0,min(len(profile)-1,round(x-.15*pitch)))
        return np.percentile(profile[lo:max(lo+1,round(x+.15*pitch))],30)
    result=[]
    for x in origin+pitch*np.arange(1,count):
        result.append((level(x-.5*pitch)+level(x+.5*pitch))*.5-level(x)>35)
    return np.array(result)


def quick_view(frame,cal):
    """Small warp for comparing hypotheses, never used as the model input."""
    h,w=frame.shape[:2]
    scale=np.array([w/cal['width'],h/cal['height']])
    mat=cv2.getPerspectiveTransform(np.float32(cal['corners'])*scale.astype('float32'),
                                   np.float32([[0,0],[799,0],[799,98],[0,98]]))
    view=cv2.warpPerspective(frame,mat,(800,144))
    if cal.get('mask_px'):
        l,r=cal['mask_px']
        view[:,:l]=0
        view[:,r:]=0
    return view


def proposals(model,frames,box=None):
    h,w=frames[0][1].shape[:2]
    x0,y0,x1,y1=box or (0,0,w,h)
    if x1-x0<400 or y1-y0<65:
        raise Unusable('候选区域太小。')
    original=dict(frames)
    sample=[(t,f[y0:y1,x0:x1]) for t,f in frames]
    sample,edges=_group(model,sample)
    sample,inv,top,bot=_straighten(sample,edges)
    b,y,sig,front,black=_profile(model,sample,top,bot)
    pitch,origin,n,found=_grid(sig,front,y-b)
    pattern=_black_pattern(black,origin,pitch,n)
    if pattern.sum()<9 or (~pattern).sum()<3:
        raise Unusable('黑键分组缺少可核对的间隔。')
    # Project the extrapolated end points into the original frame; they may
    # be outside the image. Never allow such points via manual calibration.
    groups=defaultdict(list)
    for j in range(53-n):
        notes=WHITE[j:j+n]
        target=np.diff(notes)==2
        for mirror in (False,True):
            agree=int(np.sum(pattern==(target[::-1] if mirror else target)))
            if agree<(n-1)*.67:
                continue
            l=origin-(52-j-n if mirror else j)*pitch
            r=l+52*pitch
            if mirror:
                l,r=r,l
            pts=cv2.perspectiveTransform(np.float32([[[l,b],[r,b],[r,y],[l,y]]]),inv)[0]+[x0,y0]
            if not np.isfinite(pts).all() or not cv2.isContourConvex(np.float32(pts)):
                continue
            # Exclude a border key at cropped ends from visual claims.
            limits=[int(notes[0])+(1 if j else 0),int(notes[-1])-(1 if j+n<52 else 0)]
            bounds=[round(j*800/52),round((j+n)*800/52)]
            cal=dict(width=w,height=h,method='partial',corners=pts.round(3).tolist(),
                     crop=[x0,y0,x1,y1],visible_midi=limits,mask_px=bounds,
                     white_range=[int(notes[0]),int(notes[-1])],white_count=n,
                     white_spacing=round(pitch,3),seams=found,reflected=mirror,
                     agreement=agree,intervals=n-1,sample_count=len(sample))
            checks=[]
            for t,_ in sample:
                fit=geometry_fit(quick_view(original[t],cal),limits)
                if fit['ok']:
                    checks.append((fit['contrast'],t,fit))
            if len(checks)<max(1,int(np.ceil(.37*len(sample)))):
                continue
            _,t,fit=max(checks)
            cal.update(preview_s=round(t,4),fit=fit)
            score=(agree/(n-1)+.12*len(checks)/len(sample)+
                   .08*min(1,np.median([c[0] for c in checks])/120))
            cal['geometry_score']=round(float(score),4)
            groups[(mirror,j%7)].append(cal)
    if not groups:
        raise Unusable('可见键的黑白排列未通过验证。')
    best=max(v[0]['geometry_score'] for v in groups.values())
    return sorted([c for vv in groups.values() for c in vv if c['geometry_score']>=best-.13],
                  key=lambda c:-c['geometry_score'])
