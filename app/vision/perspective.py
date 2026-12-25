"""Estimate perspective from the fan of parallel black keys in the keyboard plane."""
import cv2
import numpy as np
from scipy.stats import theilslopes

from .calibration import Unusable
from .keyboard import geometry_fit
from .partial import _group, proposals, quick_view


def estimate(model, sample):
    """Fit dx/dy as a function of horizontal position using many individual keys.

    Front and back edges alone can be horizontal even when the key spacing on
    those edges is different. Anchor the rectified scale at the front edge.
    """
    group, edges = _group(model, sample)
    if len(group) < 2:
        raise Unusable('稳定机位的清晰帧不足。')
    top, front = edges.mean(axis=1)
    depth = front - top
    h, w = group[0][1].shape[:2]
    if depth < 42 or front > h or top < 0 or np.ptp(edges, axis=1).max() > depth * .30:
        raise Unusable('当前机位不适合黑键透视校正。')
    levels = np.rint(np.linspace(top + .07*depth, top + .52*depth, 9)).astype(int)
    # Only decode nine narrow horizontal profiles. Reject moving hand shadows.
    rows = levels[:, None] + np.arange(-2, 3)[None, :]
    if rows.min() < 0 or rows.max() >= h:
        raise Unusable('黑键末端不在可见区域。')
    strips = [cv2.cvtColor(f[rows.ravel()], cv2.COLOR_BGR2GRAY) for _, f in group[:12]]
    profiles = np.median(strips, axis=0).reshape(9, 5, w).mean(1)
    centres = []
    for line in profiles:
        low, high = np.percentile(line, [15, 85])
        if high-low < 48:
            raise Unusable('黑键与白键对比不足。')
        boundaries = np.flatnonzero(np.diff(np.r_[0, (line < (high+low)*.5).astype(int), 0]))
        widths = np.diff(boundaries)[::2]
        keep = (widths >= max(2, depth*.035)) & (widths <= depth*.21)
        centres.append(boundaries.reshape(-1, 2).mean(1)[keep])
    if min(map(len, centres)) < 7:
        raise Unusable('无法跨行跟踪足够的黑键。')
    mid = len(levels)//2
    x = centres[mid]
    tracked = np.stack([p[abs(p[:, None] - x).argmin(axis=0)] for p in centres])
    slope, intercept = np.polyfit(levels-levels[mid], tracked, 1)
    residual = np.abs(tracked - intercept - np.outer(levels-levels[mid], slope))
    stable = (np.percentile(residual, 80, axis=0) < max(1.7, .012*depth)) & (abs(slope) < .6)
    if stable.sum() < 9 or np.ptp(x[stable]) < w*.52:
        raise Unusable('透视拟合缺少两侧稳定的黑键。')
    alpha, beta, _, _ = theilslopes(slope[stable], x[stable])
    support = stable & (np.abs(slope - (alpha*x+beta))*depth < max(4., depth*.045))
    if support.sum() < max(8, .58*stable.sum()) or np.ptp(x[support]) < .5*w:
        raise Unusable('两侧黑键的透视方向不一致。')
    if not .004 < abs(alpha*depth) < .23 or abs(alpha*w*.5+beta) > .42:
        raise Unusable('透视收缩幅度不足或超出可靠范围。')
    def points(flat):
        return np.float32([[x0+(alpha*x0+beta)*((front if flat else y)-levels[mid]), y]
                           for y in (top, front) for x0 in (0, w-1)])
    mat = cv2.getPerspectiveTransform(points(False), points(True))
    return mat, dict(convergence=round(float(alpha*depth), 6), tracks=int(support.sum()),
                     stable_frames=len(group))


def rectified(model, sample, box=None):
    h, w = sample[0][1].shape[:2]
    l, t, r, b = box or (0, 0, w, h)
    cropped = [(s, frame[t:b, l:r]) for s, frame in sample]
    mat, info = estimate(model, cropped)
    warped = [(s, cv2.warpPerspective(img, mat, (r-l, b-t))) for s, img in cropped]
    candidates = proposals(model, warped)
    inverse = np.linalg.inv(mat)
    validated = []
    for cal in candidates:
        xy = cv2.perspectiveTransform(np.float32([cal['corners']]), inverse)[0] + [l, t]
        if not np.isfinite(xy).all() or not cv2.isContourConvex(np.float32(xy)):
            continue
        cal.update(corners=xy.tolist(), crop=[l,t,r,b], width=w, height=h, perspective=info)
        # Validate the actual homography used later, on the ORIGINAL pixels.
        ok = [(s,geometry_fit(quick_view(frame, cal), cal['visible_midi'])) for s,frame in sample]
        ok = [(s, fit) for s, fit in ok if fit['ok']]
        if len(ok) >= max(2, int(np.ceil(.37*info['stable_frames']))):
            cal['preview_s'], cal['fit'] = max(ok, key=lambda item:item[1]['contrast'])
            cal['perspective'] = dict(info, validated=len(ok))
            validated.append(cal)
    if not validated:
        raise Unusable('校正结果未通过原始画面复核。')
    return validated
