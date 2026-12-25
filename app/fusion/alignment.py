"""Estimate video_seconds = shift + rate * performance_seconds."""
from bisect import bisect_left,bisect_right
import numpy as np
from scipy.ndimage import gaussian_filter1d

from vision.calibration import Unusable
from vision.video import FPS
from .matching import by_pitch,match


def _peak(audio,visual,hint):
    # Votes from nearby attacks of the same key, with 10 ms bins. This
    # avoids aligning unrelated hands on a common metrical pulse.
    idx=by_pitch(v for v in visual if v['visible'])
    times={p:[v['onset_s'] for v in group] for p,group in idx.items()}
    radius=300 if hint is None else 15
    center=hint or 0.
    hist=np.zeros(2*radius+1)
    for a in audio:
        t=a['onset_s']+center
        group=times.get(a['midi'],())
        lo=bisect_left(group,t-radius/100)
        hi=bisect_right(group,t+radius/100)
        for x in group[lo:hi]:
            hist[radius+round((x-t)*100)]+=1
    smooth=gaussian_filter1d(hist,2.5,mode='constant')
    i=int(smooth.argmax())
    if not smooth[i]:
        raise Unusable('没有找到能与演奏对齐的同音高击键。')
    side=smooth[np.abs(np.arange(len(hist))-i)>14]
    ratio=float(side.max()/smooth[i]) if len(side) else 0.
    if hint is None and ratio>.92:
        raise Unusable('多处音画偏移同样接近，请检查是否为同一次演奏或指定偏移秒数。')
    return center+(i-radius)/100,ratio


def _fit(pairs,shift):
    times=np.array([a['onset_s'] for a,v,r in pairs])
    deltas=np.array([v['onset_s']-a['onset_s'] for a,v,r in pairs])
    rate=1.
    if len(pairs)>=30 and np.ptp(times)>=30:
        # Estimate a gentle clock drift from medians in successive regions.
        bins=np.array_split(np.arange(len(times)),min(12,len(pairs)//8))
        x,y=np.array([(np.median(times[i]),np.median(deltas[i])) for i in bins]).T
        slopes=[(y[j]-y[i])/(x[j]-x[i]) for i in range(len(x)) for j in range(i+1,len(x))
                if x[j]-x[i]>=np.ptp(times)*.2]
        slope=float(np.median(slopes)) if slopes else 0.
        if abs(slope)>.004:
            raise Unusable('音画时钟偏差过大，请检查变速或剪辑。')
        if abs(slope)*np.ptp(times)>=.025:
            rate+=slope
    shift=float(np.median(deltas-(rate-1)*times))
    return shift,rate


def align(audio,visual,good,hint=None):
    if hint is not None and not np.isfinite(hint):
        raise ValueError('时间偏移必须是有限的秒数。')
    if not good.any():
        raise Unusable('这段画面没有足够稳定、清晰的琴键可用于判断指法。')
    shift,alias=_peak(audio,visual,hint)
    initial=match(audio,visual,shift,limit=.11)
    if len(initial)<5:
        raise Unusable('用于同步的独立击键不足 5 个。')
    shift,rate=_fit(initial,shift)
    pairs=match(audio,visual,shift,rate)
    def visible(t,pitch):
        f=round(t*FPS)
        return (0<=f<len(good) and 21<=pitch<=108 and
                bool(good[f] if good.ndim==1 else good[f,pitch-21]))
    valid_a=[a for a in audio if visible(a['onset_s']*rate+shift,a['midi'])]
    pairs=match(valid_a,visual,shift,rate)
    valid_v=[v for v in visual if v['visible']]
    if (len(pairs)<5 or len({a['midi'] for a,v,r in pairs})<3 or
            len(pairs)<.27*max(1,len(valid_a)) or
            len(pairs)<.16*max(1,len(valid_v))):
        raise Unusable('相同时间和音高的按键太少，请核对八度、镜像、机位和音轨。')
    if len(pairs)<.6*len(valid_a):
        for step in (-12,-1,1,12):
            if len(match(audio,visual,shift,rate,transpose=step))>len(pairs)*1.15:
                raise Unusable('疑似整体相差一个琴键或八度，请重新校准。')
    # Rolling local support prevents extending evidence across edits:
    # global synchronization alone never authorizes an entire video.
    aa=sorted(a['onset_s'] for a in valid_a)
    vv=sorted((v['onset_s']-shift)/rate for v in valid_v)
    pp=[a['onset_s'] for a,v,r in pairs]
    residuals=np.asarray([r for a,v,r in pairs])
    trusted=set()
    for a in valid_a:
        t=a['onset_s']
        lo,hi=bisect_left(pp,t-4.),bisect_right(pp,t+4.)
        count=hi-lo
        na=bisect_right(aa,t+4.)-bisect_left(aa,t-4.)
        nv=bisect_right(vv,t+4.)-bisect_left(vv,t-4.)
        if count<max(2,na*.24,nv*.12):
            continue
        region=residuals[lo:hi]
        if abs(float(np.median(region)))>.044 or np.median(abs(region))>.048:
            continue
        if min(abs(x-t) for x in pp[lo:hi])>2.5:
            continue
        trusted.add(a['input_id'])
    if len(trusted)<5:
        raise Unusable('局部音画同步不稳定，已保留无指法原稿。')
    info=dict(shift_s=round(shift,6),rate=round(rate,9),peak_ratio=round(alias,4),
              matched=len(pairs),visible_notes=len(valid_a),trusted_notes=len(trusted),
              median_error_ms=round(float(np.median(abs(residuals)))*1000,2),
              p90_error_ms=round(float(np.percentile(abs(residuals),90))*1000,2))
    return info,pairs,trusted
