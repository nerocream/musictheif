"""Physical white-key centres and black-key groups on a standard 88-key piano."""
import cv2
import numpy as np

# Offsets relative to the nearest white-key seam, in white-key widths.
_SHIFT = {1:-.14, 3:.14, 6:-.20, 8:0., 10:.20}
BLACK = np.asarray([p for p in range(21,109) if p%12 in _SHIFT])
WHITE = np.asarray([p for p in range(21,109) if p%12 not in _SHIFT])


def key_x(pitch, width=800):
    seam = int(np.searchsorted(WHITE,pitch))
    return (seam + _SHIFT.get(pitch%12,.5))*width/52


def _at(x):
    return np.clip(np.rint(np.asarray(x)[:,None]+[-1,0,1]).astype(int),0,799)


_B = _at([key_x(p) for p in BLACK])
_L = _at([key_x(p-1) for p in BLACK])
_R = _at([key_x(p+1) for p in BLACK])


def refine_spacing(frame, pts):
    """Choose a small projective correction using all 36 black keys.

    A one-pixel error in a corner's height can shift keys near C4 by a
    substantial fraction of a semitone. Fit endpoints and midpoint jointly.
    """
    target=np.float32([[20,0],[820,0],[820,98],[20,98]])
    mat=cv2.getPerspectiveTransform(np.float32(pts),target)
    pic=cv2.warpPerspective(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY),mat,(840,100))
    profile=pic[16:51:2].mean(axis=0)
    profile=np.convolve(profile,[.25,.5,.25],mode='same')
    a,b,c=np.mgrid[-7:8,-7:8,-10:11:2].reshape(3,-1,1)
    def at(idx):
        x=idx[:,1]/800.
        shifted=idx[:,1]+20+(1-x)*a+x*b+4*x*(1-x)*c
        return profile[np.rint(shifted).astype(int)]
    med=np.clip((at(_L)+at(_R))*.5-at(_B),-35,135).mean(axis=1)
    cost=(a*a+b*b+c*c).ravel()
    i=np.argmax(med-.14*cost)
    left,right=20+a[i,0],820+b[i,0]
    skew=c[i,0]*49/400
    adjusted=np.float32([[left,skew],[right,-skew],[right,98+skew],[left,98-skew]])
    return cv2.perspectiveTransform(adjusted[None],np.linalg.inv(mat))[0]


def geometry_fit(image,limits=None):
    """Visibility of expected black groups, independent of model/playing activity."""
    gray = cv2.cvtColor(image,cv2.COLOR_BGR2GRAY) if image.ndim==3 else image
    line = gray[16:51:3].mean(axis=0)
    delta = (line[_L].mean(axis=1)+line[_R].mean(axis=1))*.5 - line[_B].mean(axis=1)
    # Neither image padding nor a clipped neighbouring white key is evidence.
    if limits is not None:
        lo,hi=limits
        delta=delta[(BLACK-1>=lo)&(BLACK+1<=hi)]
        if len(delta)<9:
            return dict(groups=[0,0,0],visible=0,contrast=0.,ok=False)
    seen = delta > 24
    counts = [int(x.sum()) for x in np.array_split(seen,3)]
    return dict(groups=counts,visible=sum(counts),contrast=round(float(np.median(delta)),1),
                ok=bool(sum(counts)>=np.ceil(len(delta)*.58) and min(counts)>=max(1,len(delta)//12)
                        and np.median(delta)>33))


def marked(image, pitch=None, limits=None):
    """Return a preview only. The model always receives the clean image."""
    pic=image.copy() if image.ndim==3 else cv2.cvtColor(image,cv2.COLOR_GRAY2BGR)
    for p in (21,24,36,48,60,72,84,96,108):
        if limits and not limits[0]<=p<=limits[1]:
            continue
        x=int(round(key_x(p)))
        cv2.line(pic,(x,79),(x,100),(103,212,14),1,cv2.LINE_AA)
        label = 'A0' if p==21 else 'C'+str(p//12-1)
        cv2.putText(pic,label,(min(781,max(0,x-8)),117),cv2.FONT_HERSHEY_SIMPLEX,
                    .43,(0,0,0),3,cv2.LINE_AA)
        cv2.putText(pic,label,(min(781,max(0,x-8)),117),cv2.FONT_HERSHEY_SIMPLEX,
                    .43,(123,255,75),1,cv2.LINE_AA)
    if pitch and 21<=pitch<=108:
        x=round(key_x(pitch))
        y=60 if pitch%12 in _SHIFT else 97
        cv2.rectangle(pic,(x-5,3 if y==60 else 62),(x+5,y),(45,165,255),2)
        cv2.arrowedLine(pic,(x,y+30),(x,y+3),(45,165,255),2,tipLength=.35)
    return pic
