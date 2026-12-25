"""Recover a monotonic musical clock, keeping printed directions sparse."""
from dataclasses import dataclass
import math
import numpy as np


def interpolate(x, xp, fp):
    """Linear interpolation with linear tails (a last pedal release may outlive the score)."""
    u = np.asarray(x,dtype=float)
    i = np.clip(np.searchsorted(xp,u,side='right')-1,0,len(xp)-2)
    return fp[i]+(u-xp[i])*(fp[i+1]-fp[i])/(xp[i+1]-xp[i])


@dataclass
class Clock:
    q: np.ndarray
    seconds: np.ndarray
    method: str
    pauses: list

    @property
    def bpm(self):
        return 60*np.diff(self.q)/np.diff(self.seconds)

    def time(self, quarters):
        return interpolate(quarters,self.q,self.seconds)

    def quarter(self, seconds):
        return interpolate(seconds,self.seconds,self.q)

    def tempo(self, q):
        return self.bpm[np.clip(np.searchsorted(self.q,q,side='right')-1,0,len(self.q)-2)]


def attacks(score):
    groups = sorted(score.positions.items())
    x = np.asarray([k for k,_ in groups])
    y = np.asarray([np.median([n['onset_s'] for n in notes]) for _,notes in groups])
    return x,y


def _pauses(x,y,base):
    """Long isolated gaps surrounded by stable attacks. Silence alone proves no fermata."""
    out = []
    for j in np.flatnonzero(np.diff(y) > np.diff(x)*base*1.32+.12):
        a,b = x[j:j+2]
        if b-a < .45 or b-a > 3 or j<3 or j+3>=len(x):
            continue
        left, right = max(0,j-5),min(len(x)-1,j+6)
        # A later written beat sounding *before* an earlier one is evidence
        # of a grid conflict. Do not amplify the conflict by adding a fermata.
        if np.any(np.diff(y[left:right+1]) < -.08):
            continue
        pre = (y[j]-y[left])/(a-x[left])
        post = (y[right]-y[j+1])/(x[right]-b)
        extra = float(y[j+1]-y[j]-np.mean([pre,post])*(b-a))
        if (min(pre,post) > .14 and max(pre,post) < 1.6*min(pre,post)
                and extra > max(.26,.42*max(pre,post)*(b-a))):
            out.append((float(a),float(b),extra))
    return out


def fit(x,y,knots,default=120,*,regularity=1.):
    """Robust banded fit to chord medians. Penalize changes in beat length, not speed itself."""
    from scipy.sparse import diags,csr_matrix
    from scipy.sparse.linalg import spsolve
    q = np.unique(np.asarray(knots,float))
    x,y = np.asarray(x,float),np.asarray(y,float)
    if len(q)<2 or not len(x) or len(x)!=len(y) or np.any(np.diff(x)<=0):
        raise ValueError('无法拟合节拍位置。')
    prior = 60/max(20,min(360,float(default)))
    if len(x)<3 or x[-1]-x[0]<1:
        return Clock(q,(q-x[0])*prior+y[0],'sparse',[])
    slope = (y[-1]-y[0])/(x[-1]-x[0])
    if not .15 <= slope <= 4:
        slope = prior
    pauses = _pauses(x,y,slope)
    sparse = len(x)/(x[-1]-x[0])<1.42 and slope>.55
    if pauses:
        q = np.unique(np.r_[q,[a for a,b,_ in pauses],[b for a,b,_ in pauses]])
    # Deduct long holds before smoothing so they do not smear across several bars.
    def stretch(xs):
        return sum((extra*np.clip((xs-a)/(b-a),0,1) for a,b,extra in pauses),np.zeros_like(xs))
    y = y-stretch(x)
    slope = np.clip((y[-1]-y[0])/(x[-1]-x[0]),.167,3)
    factor = np.ones(len(x))
    for _ in range(4):
        coef = np.polyfit(x-x[0],y,1,w=factor)
        factor = np.minimum(1,.055/np.maximum(1e-7,abs(y-np.polyval(coef,x-x[0]))))
    if .165 <= coef[0] <= 3:
        slope = coef[0]
    intercept = np.median(y-slope*x)
    straight = q*slope+intercept
    residual = y-(x*slope+intercept)
    if (np.quantile(abs(residual),.94)<.043 and
            np.quantile(abs(residual),.985)<.075 and abs(residual[-1])<.09):
        return Clock(q,straight+stretch(q),'steady' if not pauses else 'holds',pauses)
    m = len(q)
    cell = np.clip(q.searchsorted(x,side='right')-1,0,m-2)
    w = (x-q[cell])/(q[cell+1]-q[cell])
    samples = csr_matrix((np.column_stack((1-w,w)).ravel(),
                          (np.arange(len(x)).repeat(2), np.column_stack((cell,cell+1)).ravel())),
                         shape=(len(x),m))
    first = diags([-1/np.diff(q),1/np.diff(q)],(0,1),shape=(m-1,m)).tocsr()
    second = first[1:]-first[:-1]
    weights = np.ones(len(x))
    stiffness = (.16 if sparse else 5.5)*regularity
    reg = np.full(m-2,stiffness)
    fit = straight
    for _ in range(7):
        # IRLS: rapid, persistent changes get less smoothing than isolated off-grid notes.
        data = samples.T @ diags(weights)
        system = data@samples + second.T@diags(reg)@second + .008*(first.T@first)
        fit = spsolve(system.tocsc(),data@y + .008*(first.T@np.full(m-1,slope)))
        weights = np.minimum(1.,(.15 if sparse else .052)/np.maximum(.00001,abs(samples@fit-y)))**1.5
        # A relatively empty, slowly moving line has few redundant observations.
        # Its long held beats need stronger anchors than a flurry of fast ornaments.
        if sparse:
            weights = np.maximum(weights,.42)
        reg = np.maximum(min(stiffness,.012 if sparse else .08),stiffness/(1+(abs(second@fit)/(.065 if sparse else .042))**2))
    steps = np.clip(first@fit, .16667,3)*np.diff(q)
    times = np.r_[0,np.cumsum(steps)]
    times += np.median(y-samples@times)
    times += stretch(q)
    if not np.all(np.isfinite(times)) or np.any(np.diff(times)<=0):
        raise ValueError('估计的速度曲线异常。')
    return Clock(q,times,'adaptive',pauses)


def original_tempo(midi,x,y,knots):
    """Keep authored MIDI changes exactly when DuET and input quarter units agree."""
    import mido
    ticks = midi.ticks_per_beat
    t = 0
    tempo = {0:500000}
    authored = False
    for m in mido.merge_tracks(midi.tracks):
        t += m.time
        if m.type=='set_tempo' and m.tempo>0:
            tempo[t] = m.tempo
            authored = True
    if not authored or len(x)<4:
        return None
    changes = np.asarray(sorted(tempo))/ticks
    rate = np.asarray([tempo[k] for k in sorted(tempo)])/1e6
    stamp = np.r_[0,np.cumsum(np.diff(changes)*rate[:-1])]
    ids = np.maximum(0,stamp.searchsorted(y,side='right')-1)
    original = changes[ids]+(y-stamp[ids])/rate[ids]
    offset = round(float(np.median(original-x))*ticks)/ticks
    # Do not move authored bar-line events by a few milliseconds of human attack jitter.
    grid = round(offset*12)/12
    if abs(offset-grid)<.022:
        offset = grid
    if np.quantile(abs(original-x-offset),.9) > (.075 if len(set(tempo.values()))>1 else .025):
        return None
    mapped = changes-offset
    q = np.unique(np.r_[knots,mapped[(mapped>0)&(mapped<knots[-1])]])
    idx = np.maximum(0,mapped.searchsorted(q,side='right')-1)
    return Clock(q,stamp[idx]+(q-mapped[idx])*rate[idx],'midi',[])


def _error(delta):
    # Bound the influence of isolated ornaments and misplaced attacks.
    d = abs(delta)
    return float(np.mean(np.minimum(.15,d))+.30*np.median(d)+.25*np.quantile(np.minimum(.25,d),.90))


def _select_clock(base,x,y,knots,default):
    """Allow rubato when the original smoother misses many positions.

    Validate interpolation on whole held-out chord positions. An improvement
    at the training anchors alone cannot justify a more flexible clock.
    """
    if base.method!='adaptive' or len(x)<24:
        return base,{}
    initial = abs(base.time(x)-y)
    if np.quantile(initial,.9)<.040:
        return base,{}
    # Keep the edges and both ends of a fermata anchored in every fold.
    test = np.arange(len(x))%3
    test[[0,-1]] = -1
    for a,b,_ in base.pauses:
        test[(x==a)|(x==b)] = -1
    if np.count_nonzero(test>=0)<15:
        return base,{}
    def validate(k):
        held = []
        for i in range(3):
            take = test==i
            train = ~take
            if not take.any():
                continue
            trial=fit(x[train],y[train],knots,default,regularity=k)
            held.append(trial.time(x[take])-y[take])
        return _error(np.concatenate(held))
    def roughness(c):
        return np.quantile(abs(np.diff(np.log(c.bpm))),[.5,.90])
    original = _error(initial)
    best_loss = original
    best,cv0 = base,None
    detail = {}
    for k in (.25,.07):
        clock=fit(x,y,knots,default,regularity=k)
        delta=abs(clock.time(x)-y)
        loss=_error(delta)
        if (loss > .86*original or loss > .95*best_loss or
                np.quantile(delta,.9) > np.quantile(initial,.9) or
                np.count_nonzero(delta>.05)>np.count_nonzero(initial>.05) or
                np.any(roughness(clock)>np.maximum([.16,.52],roughness(base)*1.1))):
            continue
        if cv0 is None:
            cv0=validate(1.)
        cv=validate(k)
        if cv>cv0*1.03 or cv>detail.get('held_out_s',cv)*1.03:
            continue
        best,best_loss=clock,loss
        detail=dict(regularity=k,baseline_s=round(cv0,6),held_out_s=round(cv,6))
    return best,detail


def clock_stats(clock,x,y):
    delta = abs(clock.time(x)-y)
    return dict(method=clock.method,positions=len(x),origin_s=round(float(clock.seconds[0]),5),
                median_ms=round(float(np.median(delta))*1000,1),
                p90_ms=round(float(np.quantile(delta,.9))*1000,1),
                minimum=round(float(clock.bpm.min()),2),maximum=round(float(clock.bpm.max()),2))


def perform_clock(score,midi=None,*,refine=True):
    x,y = attacks(score)
    knots = [round(b.start+i,8) for b in score.bars for i in range(math.ceil(b.length-1e-8))]
    knots.append(score.end)
    source = original_tempo(midi,x,y,knots) if midi is not None else None
    base = score.tree.find('.//sound[@tempo]')
    default = float(base.get('tempo')) if base is not None else 120
    clock = source or fit(x,y,knots,default)
    tuning = {}
    if source is None and refine:
        try:
            clock,tuning=_select_clock(clock,x,y,knots,default)
        except (ValueError, ArithmeticError, np.linalg.LinAlgError):
            # A thin or singular validation fold cannot replace a usable first fit.
            pass
    stats = clock_stats(clock,x,y)
    if tuning:
        stats['refinement']=tuning
    return clock,stats
