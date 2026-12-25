"""Find axis-aligned five-line systems, independently of hands and falling bars."""
from dataclasses import dataclass
import cv2
import numpy as np


@dataclass
class System:
    left: int
    top: int
    right: int
    bottom: int
    space: float
    dark: bool
    score: float
    staves: int = 1

    @property
    def width(self):
        return self.right - self.left

    def aligned(self, other):
        overlap = min(self.right, other.right) - max(self.left, other.left)
        return (self.dark == other.dark and overlap > .69 * max(self.width, other.width)
                and .76 < self.space / other.space < 1.32)


def _lines(gray):
    h, w = gray.shape
    # A vertical close rejects paper colour and shadows. Preserve faint grey
    # antialiasing down to about 3 pixels per staff space.
    horizontal = cv2.morphologyEx(gray, cv2.MORPH_CLOSE,
                                  np.ones((1, max(15, w // 48) | 1), np.uint8))
    contrast = cv2.subtract(cv2.morphologyEx(horizontal, cv2.MORPH_CLOSE,
                                            np.ones((9, 1), np.uint8)), horizontal)
    # Work along each scan line independently: a note or a bar crossing all
    # five rules must not fuse connected components or split the staff.
    score = cv2.reduce(contrast,1,cv2.REDUCE_SUM,dtype=cv2.CV_32F).ravel()
    peaks = np.flatnonzero((score > w*5) & (score >= np.roll(score,1))
                           & (score > np.roll(score,-1)))
    result=[]
    for y in peaks:
        ix = np.flatnonzero(contrast[y] > 18)
        for part in np.split(ix,np.flatnonzero(np.diff(ix)>max(9,w//50))+1):
            if len(part) < max(57, w*.105):
                continue
            a,b = int(part[0]),int(part[-1])+1
            if len(part) < .63 * (b-a):
                continue
            block=contrast[max(y-1,0):y+2,a:b].sum(axis=1,dtype=float)
            pos=max(y-1,0)+float(np.average(np.arange(len(block)),weights=block))
            result.append((pos,a,b))
    return result


def _activity(gray, x, y, right, bottom, space):
    """Require compact ink between the rules. Empty staves and grids fail."""
    h, w = gray.shape
    a, b = max(0, round(y - 1.6 * space)), min(h, round(bottom + 1.6 * space))
    region = gray[a:b, x:right]
    light = int(np.percentile(region[::2, ::3], 82))
    if light < 105:
        return 0.
    mask = (region < light - (109 if space < 5 else 69)).astype(np.uint8)
    if mask.mean() > .45:
        return 0.
    # Compact symbols must remain after removing both long rules and stems.
    d = max(2, round(.5 * space))
    thick = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((d, d), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(thick)
    if len(stats) <= 1:
        return 0.
    _, _, dx, dy, size = stats[1:].T
    count = np.count_nonzero((dx >= .5 * space) & (dy >= .47 * space)
                             & (dx < 4.3 * space) & (dy < 4.9 * space)
                             & (size > .27 * space**2))
    if count < 2:
        return 0.
    return min(1., .44 + count / 19 + .08 * min(2, space / 5))


def _staves(gray, dark):
    lines = _lines(gray)
    found = []
    for i, (y, left, right) in enumerate(lines):
        if any(r.top - 1 <= y < r.bottom and r.left < (left + right) / 2 < r.right for r in found):
            continue
        options = []
        for yy, x, r in lines[i + 1:]:
            if yy - y > min(190, (right - left) / 6):
                break
            if min(r, right) - max(left, x) >= .72 * (right - left):
                options.append((yy, x, r))
        for bottom, x, r in options:
            space = (bottom - y) / 4
            if space < 2.45:
                continue
            group = [(y, left, right), (bottom, x, r)]
            for k in range(1, 4):
                target = y + k * space
                nearest = min(options, key=lambda line: abs(line[0] - target))
                if abs(nearest[0] - target) > max(.92, space * .116):
                    break
                group.append(nearest)
            if len(group) < 5:
                continue
            a, b = (int(np.median(ls)) for ls in zip(*(row[1:] for row in group)))
            if b - a < 28 * space:
                continue
            # A sixth or further equally spaced line indicates tablature or
            # graph paper. A ledger segment does not span most of the staff.
            if any((abs(yy-bottom-space) < .18 * space or abs(yy-y+space) < .18 * space)
                   and min(b,r2)-max(a,x2) > .76*(b-a) for yy,x2,r2 in lines):
                continue
            strength = _activity(gray, a, y, b, bottom, space)
            found.append(System(a, round(y), b, round(bottom), float(space), dark, float(strength)))
            break
    return found


def _bridge(gray, a, b):
    """Verify a grand staff by a barline that crosses the inter-staff gap."""
    left, right = max(a.left, b.left), min(a.right, b.right)
    gap = gray[a.bottom:b.top, left:right]
    if not gap.size:
        return False
    if a.dark:
        gap = 255 - gap
    # Do not confuse the outer edge of a video or page with a measure bar.
    mid = gap[:, max(1, int(a.space)):-max(1, int(a.space))]
    return mid.size and (mid < 186).mean(axis=0).max() > .86


def systems(image):
    if image is None or min(image.shape[:2]) < 24:
        return []
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    staves = _staves(gray, False) + _staves(255 - gray, True)
    staves.sort(key=lambda v: (v.top, v.left))
    result = []
    while staves:
        a = staves.pop(0)
        b = next((s for s in staves if a.aligned(s) and s.top > a.bottom), None)
        if b:
            gap = (b.top - a.bottom) / a.space
            if 1.55 <= gap <= 16 and ((gap < 6 and min(a.score,b.score)) or _bridge(gray, a, b)):
                staves.remove(b)
                a = System(min(a.left,b.left), a.top, max(a.right,b.right), b.bottom,
                           (a.space+b.space)/2, a.dark, max(a.score,b.score), 2)
        if a.score>=.5:
            result.append(a)
    return result


def columns(rows):
    pages = []
    for row in sorted(rows,key=lambda r:r.left):
        col = next((c for c in pages if c[0].aligned(row)), None)
        if col is None:
            pages.append([row])
        else:
            col.append(row)
    for page in pages:
        page.sort(key=lambda r:r.top)
    return pages


def bounds(row, page, width, height):
    margin = round(5.5 * row.space)
    xpad = round(3.6 * row.space)
    i = page.index(row)
    a = max(0, row.top - margin)
    b = min(height, row.bottom + margin)
    if i:
        a = max(a, (page[i-1].bottom + row.top) // 2)
    if i+1 < len(page):
        b = min(b, (page[i+1].top + row.bottom) // 2)
    return max(0,row.left-xpad), a, min(width,row.right+xpad), b


def regions(samples):
    out = []
    for i, (t, pic) in enumerate(samples):
        h, w = pic.shape[:2]
        start = max(0., (samples[i-1][0] + t)/2) if i else 0.
        end = ((samples[i+1][0] + t)/2 if i+1 < len(samples)
               else t + max(1., .5*(t-samples[i-1][0]) if i else t))
        for page in columns(systems(pic)):
            boxes = [bounds(r,page,w,h) for r in page]
            box = [round(v / dim, 6) for v,dim in zip(
                (min(b[0] for b in boxes),boxes[0][1],max(b[2] for b in boxes),boxes[-1][3]),(w,h,w,h))]
            confidence = round(float(np.mean([r.score for r in page])), 3)
            if len(page) == 1 and page[0].staves == 1 and confidence < .63:
                continue
            out.append(dict(start_s=round(start,5),end_s=round(end,5),box=box,confidence=confidence))
    return out
