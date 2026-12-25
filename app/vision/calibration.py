"""KeyNet proposes the corners. Keyboard geometry and note agreement validate them."""
import json
from pathlib import Path

import cv2
import numpy as np

from engine import bundle, executable
from .keyboard import geometry_fit, refine_spacing
from .video import Rectifier, preview, SIZE, in_hand_range


class Unusable(ValueError):
    """No safe visual evidence. Keep the audio/MIDI score intact."""


def validate(data, size):
    if isinstance(data,(str,Path)):
        data=json.loads(Path(data).read_text(encoding='utf-8-sig'))
    w,h=size
    if (data['width'],data['height'])!=(w,h):
        raise Unusable('分辨率与标定不一致，请重新点选四角。')
    pts=np.asarray(data['corners'],np.float32)
    if pts.shape!=(4,2) or not np.isfinite(pts).all() or np.any(pts<0) or np.any(pts>=[w,h]):
        raise Unusable('键盘四角必须在原视频画面以内。')
    if not cv2.isContourConvex(pts):
        raise Unusable('请依次点 A0 后沿、C8 后沿、C8 前沿、A0 前沿。')
    back,right,front,left=np.linalg.norm(pts-np.roll(pts,1,axis=0),axis=1)[[1,2,3,0]]
    if min(back,front)<500 or min(left,right)<44 or not 4.6<(back+front)/(left+right)<15:
        raise Unusable('键盘过小、视角过斜或四角顺序有误。需要完整俯拍 88 键。')
    if max(back,front)/min(back,front)>1.28 or max(left,right)/min(left,right)>1.55:
        raise Unusable('键盘透视变化过大，请检查琴键边缘。')
    if data.get('method')=='rectified' and (w,h)!=SIZE:
        raise Unusable('已校正的视频必须是 800 × 144。')
    return dict(data,width=w,height=h,corners=pts.astype(float).round(3).tolist())


def load_keynet():
    import onnxruntime as ort
    cfg=ort.SessionOptions()
    cfg.intra_op_num_threads=2
    cfg.inter_op_num_threads=1
    return ort.InferenceSession(str(bundle('keynet')/'keynet.onnx'),sess_options=cfg,
                                providers=['CPUExecutionProvider'])


def heatmaps(model, frame, width, height):
    rgb=cv2.resize(frame,(width,height),interpolation=cv2.INTER_AREA)[:,:,::-1]
    x=rgb.astype(np.float32)/255.
    x=(x-np.float32([.485,.456,.406]))/np.float32([.229,.224,.225])
    heat,pres=model.run(['heatmaps','presence'],{'image':x.transpose(2,0,1)[None]})
    return heat[0],float(pres.item())


def _points(model, frame, width, height):
    heat,pres=heatmaps(model, frame, width, height)
    if pres<.76:
        raise Unusable('画面里未检测到完整键盘。')
    pts=[]
    peaks=[]
    for layer in heat[:4]:
        y,x=np.unravel_index(layer.argmax(), layer.shape)
        peaks.append(float(layer[y,x]))
        # Subpixel centre of mass of a small neighbourhood of the local peak.
        y0,x0=max(0,y-2),max(0,x-2)
        roi=layer[y0:y+3,x0:x+3]**2
        yy,xx=np.indices(roi.shape)
        pts.append([(x0+.5+np.average(xx,weights=roi))*frame.shape[1]/layer.shape[1],
                    (y0+.5+np.average(yy,weights=roi))*frame.shape[0]/layer.shape[0]])
    if min(peaks)<.063 or np.mean(peaks)<.16:
        raise Unusable('键盘边界不完整，请手动标定四角。')
    return np.asarray(pts), min(peaks)


def _boundary(image, expected, sign, radius, lo, hi):
    """Robustly fit one long light/dark edge in an approximate keybed view."""
    a,b=expected-radius,expected+radius+1
    diff=(image[a+2:b+2,lo:hi]-image[a-2:b-2,lo:hi])*sign
    pos=diff.argmax(axis=0)
    valid=diff.max(axis=0)>44
    if valid.sum() < .24*(hi-lo):
        return np.array([expected,expected],float)
    x=np.arange(lo,hi)[valid].astype(float)
    y=pos[valid]+a
    # Use modal line, ignoring fingers, highlights and black-key tips.
    for _ in range(3):
        if len(x)<8:
            return np.array([expected,expected],float)
        vx,vy,x0,y0=cv2.fitLine(np.float32(np.column_stack((x,y))),
                               cv2.DIST_WELSCH,0,.01,.01).ravel()
        if abs(vx)<.1:
            return np.array([expected,expected],float)
        slope=vy/vx
        keep=np.abs(y-y0-slope*(x-x0))<=3
        x,y=x[keep],y[keep]
    return np.clip(y0+slope*(np.array([lo,hi])-x0),a,b-1)


def _refine(frame, pts):
    """Remove perspective error from a one- or two-pixel bias at one corner."""
    target = np.float32([[40,40],[840,40],[840,138],[40,138]])
    mat=cv2.getPerspectiveTransform(np.float32(pts),target)
    gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
    im=cv2.warpPerspective(gray,mat,(880,178)).astype(np.float32)
    im=cv2.GaussianBlur(im,(3,3),.7)
    t=_boundary(im,40,1,26,40,840)
    b=_boundary(im,138,-1,26,40,840)
    left=_boundary(im.T,40,1,25,48,122)
    right=_boundary(im.T,840,-1,25,48,122)
    if min(b-t)<76 or max(b-t)>124:
        return pts
    # The outer edges are usually close to vertical after the first warp.
    left=np.median(left)
    right=np.median(right)
    refined=np.float32([[left,t[0]],[right,t[1]],[right,b[1]],[left,b[0]]])
    return cv2.perspectiveTransform(refined[None],np.linalg.inv(mat))[0]


def manual_preview(frame,points,second):
    """Snap imprecise mouse clicks only when the local black-key test improves."""
    w,h=frame.shape[1::-1]
    initial=validate(dict(method='manual',width=w,height=h,corners=points,preview_s=second),(w,h))
    raw=np.float32(initial['corners'])
    edges=_refine(frame,raw)
    candidates=[]
    for corners in (raw,edges,refine_spacing(frame,edges)):
        try:
            adjusted=validate(dict(initial,corners=corners),(w,h))
            view=Rectifier(adjusted)(frame)
            fit=geometry_fit(view)
        except ValueError:
            continue
        if fit['ok']:
            candidates.append(((fit['visible'],fit['contrast']),adjusted,view))
    if not candidates:
        raise Unusable('黑键分组未通过检查，请核对顺序或换一帧再选。')
    _,cal,pic=max(candidates,key=lambda item:item[0])
    return cal,pic


def locate(model, frame):
    h,w=frame.shape[:2]
    pts,_=_points(model,frame,256,256)
    margin=np.maximum([15,15],np.ptp(pts,axis=0)*[.055,.36])
    left,top=np.maximum(0,np.floor(pts.min(0)-margin).astype(int))
    right,bottom=np.minimum([w,h],np.ceil(pts.max(0)+margin).astype(int))
    if bottom-top<55 or right-left<500:
        raise Unusable('未找到足够清晰的 88 键键盘。')
    fine,peak=_points(model,frame[top:bottom,left:right],768,160)
    fine+=np.array([left,top])
    candidates=[]
    edges=_refine(frame,fine)
    for corners in [fine,edges,refine_spacing(frame,edges)]:
        try:
            cal=validate(dict(width=w,height=h,corners=corners,method='keynet',
                              min_peak=round(peak,4)),(w,h))
            pic=Rectifier(cal)(frame)
            # A mirrored video must still read bass to treble.
            for reflected in (False,True):
                fit=geometry_fit(pic[:,::-1] if reflected else pic)
                if reflected:
                    cal=dict(cal,corners=[cal['corners'][i] for i in [1,0,3,2]],reflected=True)
                candidates.append(((fit['ok'],fit['visible'],fit['contrast']),cal))
        except ValueError:
            continue
    if not candidates:
        raise Unusable('自动定位四角失败。')
    return max(candidates,key=lambda item:item[0])[1]


def full_keyboard(source, manual=None, seconds=None, model=None, binary=None, hand_ranges=None):
    cv2.setNumThreads(1)
    binary=binary or executable('ffmpeg')
    frame=preview(source,0,binary)
    size=frame.shape[1::-1]
    if manual is not None:
        cal=validate(manual,size)
        # Save the chosen calibration preview even if the opening is black.
        if cal.get('preview_s'):
            try:
                frame=preview(source,float(cal['preview_s']),binary)
            except ValueError:
                pass
        return cal,Rectifier(cal)(frame)
    if size==SIZE:
        exact=dict(method='rectified',width=800,height=144,
                   corners=[[0,0],[799,0],[799,98],[0,98]])
        if geometry_fit(frame)['ok']:
            return exact,frame
    model=model or load_keynet()
    best=None
    length=seconds or 30
    times=[0,min(4.,length*.33),min(14.,length*.67),length*.52,length*.81]
    if hand_ranges:
        times.extend((a+b)/2 for a,b in hand_ranges[:6])
    for t in dict.fromkeys(times):
        if not in_hand_range(hand_ranges,t):
            continue
        try:
            if t:
                frame=preview(source,t,binary)
        except ValueError:
            continue
        for code in (None,1,-1,0) if t and not best else (None,):
            try:
                cal=locate(model,frame if code is None else cv2.flip(frame,code))
                if code is not None:
                    points=np.asarray(cal['corners'])
                    if code in (1,-1): points[:,0]=size[0]-1-points[:,0]
                    if code in (0,-1): points[:,1]=size[1]-1-points[:,1]
                    cal=validate(dict(cal,corners=points,search_flip=code),size)
                rect=Rectifier(cal)(frame)
                fit=geometry_fit(rect)
                if fit['ok'] and (best is None or fit['contrast']>best[0]):
                    cal.update(preview_s=round(t,3),fit=fit)
                    best=(fit['contrast'],cal,rect)
                    if fit['visible']>=31 and min(fit['groups'])>=9:
                        return best[1:]
                    break
            except ValueError:
                continue
    if not best:
        raise Unusable('未检测到完整的 88 键边界。')
    return best[1:]


def resolve(source, manual=None, seconds=None, **options):
    """Return a preview, or validate multiple plausible layouts with MIDI during a job."""
    if manual is not None:
        return full_keyboard(source,manual,seconds)
    from .localize import Localizer
    return Localizer(source,seconds,**options).resolve()
