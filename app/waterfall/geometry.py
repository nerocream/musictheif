"""Find horizontal keyboard bands by the repeating two/three black-key pattern.

Coordinates are image pixels. The label of a column is a *relative* semitone
until both outer boundaries, a manual range or acoustic evidence fix its octave.
"""
from dataclasses import dataclass

import cv2
import numpy as np

from vision.keyboard import WHITE

_WHITE = (0,2,4,5,7,9,11)
_BLACK = (1,3,6,8,10)
_FLAT = np.array([1.,2.,4.,5.,6.])
_OFFSET = np.array([-.14,.14,-.20,0.,.20])


@dataclass
class Board:
    width: int
    height: int
    line: int
    left: float
    right: float
    step: float
    c: float
    physical: float
    origin: int | None
    sign: int = 1
    manual: bool = False

    def lanes(self):
        out = []
        for octave in range(-2,10):
            for idx,p in enumerate(_WHITE):
                x = self.c+(7*octave+idx+.5)*self.step
                if self.left<=x<self.right:
                    out.append((x,12*octave+p))
            for off,p in zip(_FLAT+self.physical*_OFFSET,_BLACK):
                x = self.c+(7*octave+off)*self.step
                if self.left+.20*self.step<=x<self.right-.20*self.step:
                    out.append((float(x),12*octave+p))
        return sorted(out)

    def similar(self,other):
        return (abs(self.line-other.line)<max(5,self.step*.42)
                and abs(self.step-other.step)<.012*self.step
                and abs((self.c-other.c+3.5*self.step)%(7*self.step)-3.5*self.step)<.28*self.step)


def manual_board(size, settings):
    """A white-key endpoint pair, plus an explicit strike line on the full image."""
    w,h = size
    a,b,y = [float(settings[k]) for k in ('left','right','line')]
    lo,hi = [int(settings[k]) for k in ('low','high')]
    if not (0<=a<b<=1 and 0<y<1 and lo in WHITE and hi in WHITE and hi>lo):
        raise ValueError('请用白键指定左右边界，并将触键线放在键盘上沿。')
    count = int(np.sum((lo<=WHITE)&(WHITE<=hi)))
    d = w*(b-a)/count
    if count<7 or d<5 or y*h<max(14,d):
        raise ValueError('可见键盘或音条区域过窄。')
    reverse = bool(settings.get('mirror'))
    base = hi if reverse else lo
    # Reflection through D preserves black-key groups and interchanges C and E.
    pc = (4-base)%12 if reverse else base%12
    c = a*w-_WHITE.index(pc)*d
    return Board(w,h,round(y*h),a*w,b*w,d,c,float(bool(settings.get('physical'))),
                 base+pc if reverse else base-pc,-1 if reverse else 1,True)


def _runs(mask):
    edges = np.flatnonzero(np.diff(mask.astype(np.int8),prepend=0,append=0))
    return edges[::2],edges[1::2]


def _fit(centres,step,offset):
    # Each detected black key casts five possible votes for a C boundary.
    pitch = _FLAT+offset*_OFFSET
    votes = (centres[:,None]/step-pitch)%7
    hist = np.bincount(np.rint(votes.ravel()*10).astype(int)%70,minlength=70)
    scores = hist+np.roll(hist,1)+np.roll(hist,-1)
    c = scores.argmax()*.1*step
    for tol in (.29,.205):
        q = (centres-c)/step
        octave = np.rint((q[:,None]-pitch)/7)
        positions = pitch+7*octave
        dist = abs(q[:,None]-positions)
        idx = dist.argmin(axis=1)
        x = positions[np.arange(len(centres)),idx]
        good = abs(q-x)<tol
        n = int(good.sum())
        if n<8 or n<len(centres)*.69 or np.ptp(x[good])<10:
            return None
        u,v = x[good],centres[good]
        u0,v0 = u.mean(),v.mean()
        step = float(np.dot(u-u0,v-v0)/np.dot(u-u0,u-u0))
        c = v0-u0*step
    error = float(np.mean(abs(v-(c+u*step)))/step)
    density = n/(np.ptp(u)*5/7+1)
    if density<.62 or error>.115:
        return None
    return n*(1-error*1.8),float(step),float(c%(7*step)),float(offset)


def _pattern(profile):
    w = len(profile)
    low,high = np.percentile(profile,(13,84))
    if high-low<52 or high<80:
        return
    a,b = _runs(profile < (low+high)*.5)
    width = b-a
    idx = (width>=max(3,.004*w))&(width<w*.065)
    if not 8<=idx.sum()<=55:
        return
    centre = (a[idx]+b[idx])*.5
    # Five successive black keys span precisely seven white-key intervals
    # even when the manufacturer offsets the individual black keys.
    gaps = (centre[5:]-centre[:-5])/7
    gaps = gaps[(gaps>=max(5,w/110))&(gaps<=w/10)]
    if not gaps.size:
        return
    scale = float(np.median(gaps))
    valid = gaps[abs(gaps-scale)<.07*scale]
    if not valid.size:
        return
    d = float(np.median(valid))
    if not .25<=np.median(width[idx])/d<=.90:
        return
    fits = [_fit(centre,d,k) for k in (0.,1.)]
    return max((f for f in fits if f),default=None)


def _bounds(gray,line,d,c,physical):
    h,w = gray.shape
    window = gray[line:min(h,line+max(4,round(d*2)))]
    lit = np.flatnonzero(np.median(window,axis=0)>max(78,np.percentile(window,82)*.7))
    if not lit.size:
        return None
    left,right = float(lit[0]),float(lit[-1]+1)
    # A complete 88-key board has 52 white keys, A0..C8. Shorter ranges
    # stay unlabelled regardless of which industry keyboard size looks nearest.
    origin,sign = None,1
    if abs((right-left)/d-52)<.52:
        forward = (left+2*d-c)/(7*d)
        reverse = (left-2*d-c)/(7*d)
        for n,s in ((forward,1),(reverse,-1)):
            if abs(n-round(n))*7<.23:
                sign = s
                origin = (24-12*round(n)) if s==1 else (112+12*round(n))
                break
    return Board(w,h,int(line),left,right,d,c,physical,origin,sign)


def locate(image):
    """Find the upper edge of the black-key band, not the bottom of the frame."""
    gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    h,w = gray.shape
    delta = max(2,h//112)
    profiles = cv2.blur(gray,(1,3))
    found = []
    for y in range(max(12,h//9),h-4,delta):
        fit = _pattern(profiles[y])
        if fit:
            found.append((y,fit))
    if not found:
        return None
    groups = []
    for y,fit in found:
        if (not groups or y-groups[-1][-1][0]>2*delta
                or abs(fit[1]-groups[-1][-1][1][1])>.025*fit[1]):
            groups.append([])
        groups[-1].append((y,fit))
    groups = [g for g in groups if len(g)>=2]
    if not groups:
        return None
    group = max(groups,key=lambda g:max(k[0] for y,k in g)*min(5,len(g)))
    _,d,c,physical = max((k for y,k in group))
    # Find the first row with both bright white keys AND correctly phased
    # dark black keys. Score lines and a thin coloured strike strip fail this.
    x = np.arange(-7,65)
    whites = np.rint(c+(x+.5)*d).astype(int)
    blacks = np.rint(c+(7*np.arange(-1,10)[:,None]+_FLAT+physical*_OFFSET)*d).astype(int).ravel()
    whites,blacks = (v[(v>=0)&(v<w)] for v in (whites,blacks))
    start = max(0,group[0][0]-delta*2)
    end = min(h,group[0][0]+delta*2)
    contrast = gray[start:end,whites].mean(1)-gray[start:end,blacks].mean(1)
    valid = np.flatnonzero(contrast>=max(42.,np.max(contrast)*.62))
    if not valid.size:
        return None
    return _bounds(gray,start+valid[0],d,c,physical)
