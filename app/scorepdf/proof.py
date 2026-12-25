"""Optical cross-checks on local PDF strips. Do not invent missing notes."""
from collections import defaultdict
from copy import deepcopy
from functools import lru_cache
from xml.etree import ElementTree as ET

import cv2
import numpy as np

from scoreedit import Notation, UID


def _hook(image, row, staff, above):
    """Locate a long regular dashed rule with its short terminal hook."""
    space = row['space']
    if space < 7:
        return
    bottom = row['bottom'] if staff == row['staves'] else row['top']+4*space
    y0 = bottom-4*space if above else bottom
    dy = 1 if above else -1
    ink = image < 195
    choices = []
    for v in range(round(1.25*space), round(4.65*space)):
        y = round(y0 - dy*v)
        if not 0 <= y < len(ink):
            continue
        changes = np.diff(np.r_[0,ink[y],0])
        starts, ends = np.flatnonzero(changes > 0), np.flatnonzero(changes < 0)
        lengths = ends-starts
        eligible = np.where((lengths > .21*space) & (lengths < .82*space))[0]
        if len(eligible) < 9:
            continue
        xs = starts[eligible]
        # A barline can merge two adjacent dashes into a longer stroke.
        for run in np.split(eligible, np.flatnonzero(np.diff(xs)>2.4*space)+1):
            if len(run)<9 or starts[run[-1]]-starts[run[0]] < 6*space:
                continue
            pitch = np.diff(starts[run])
            if (not .48*space <= np.median(pitch) <= 1.4*space or
                    np.median(abs(pitch-np.median(pitch))) > .15*space):
                continue
            # A barline intersecting the rule continues far beyond this hook.
            for end in range(ends[run[-1]]-2,ends[run[-1]]+2):
                if end >= row['right']-space or end < row['left']:
                    continue
                column = ink[:, end]
                def band(a,b):
                    sample = y + dy*np.arange(round(a*space),round(b*space))
                    if sample.min()<0 or sample.max()>=len(ink):
                        return 0
                    return column[sample].mean()
                if band(.15,1.) > .48 and band(1.19,1.8)<.25 and band(-.85,-.25)<.18:
                    choices.append((len(run), int(starts[run[0]]), end))
    if choices:
        return max(choices)[1:]


def _shifts(doc, by_id, rows, image, bars, changes):
    """homr describes each system separately; check where its 8va really ends."""
    active = {}
    duos = []
    for i,m in enumerate(doc.bars):
        for d in m.findall('direction'):
            v = d.find('direction-type/octave-shift')
            if v is None or v.get('size') != '8' or d.find('offset') is not None:
                continue
            staff = int(d.findtext('staff','1'))
            key = staff,v.get('number','1')
            if v.get('type') in ('down','up'):
                active[key] = i,d,v.get('type')=='down'
            elif v.get('type')=='stop' and key in active:
                begin, start, above = active.pop(key)
                duos.append((staff,begin,start,i,d,above))
    for staff,begin,start,end,stop,above in duos:
        owner = bars[begin]['row']
        row = rows[owner]
        if row.get('weak') or rows[owner].get('skip'):
            continue
        found = _hook(image(owner),row,staff,above)
        if not found:
            continue
        left,right = found
        inside = False
        group = []
        for i in range(begin, end+1):
            for el in doc.bars[i]:
                if el is start:
                    inside = True
                elif el is stop:
                    inside = False
                elif inside and el.tag=='note' and int(el.findtext('staff','1'))==staff:
                    n = doc.notes[int(el.get(UID))]
                    if not n.rest:
                        group.append(n)
        if not group or any(n.uid not in by_id or 'x' not in by_id[n.uid]
                            or by_id[n.uid]['row']!=owner for n in group):
            continue
        s = row['space']
        points = [by_id[n.uid]['x'] for n in group]
        if abs(points[0]-left)>3*s or len({n.voice for n in group})>1:
            continue
        k = next((j for j,x in enumerate(points) if x>right),None)
        if k is None:
            continue
        if (not k or not .22*s < right-max(points[:k]) < 4*s or min(points[k:])-right < .56*s
                or group[k].anchor!=group[k].uid or group[k].tied_in or group[k-1].tied_out
                or any(n.elem.find('pitch/octave') is None for n in group[k:])):
            bars[group[0].bar]['issues'].append('八度线终点待核对')
            continue
        delta = -1 if above else 1
        if any(not 21 <= n.midi+12*delta <= 108 for n in group[k:]):
            continue
        # Move the stop to the next chord, restoring *sounding* octave in
        # MusicXML while leaving the printed staff positions untouched.
        m = doc.bars[group[k].bar]
        doc.bars[end].remove(stop)
        m.insert(list(m).index(group[k].elem),stop)
        for n in group[k:]:
            octv = n.elem.find('pitch/octave')
            octv.text = str(int(octv.text)+delta)
            n.midi += delta*12
            by_id[n.uid]['midi'] = n.midi
        changes.append(dict(kind='octave',bar=group[k].bar+1,notes=len(group)-k))
    # Merge adjacent segments of the same continuation across a line break.
    for staff,_,__,end,stop,above in duos:
        m = doc.bars[end]
        if stop not in list(m):
            continue
        k = list(m).index(stop)
        for s,b,start,_,__,up in duos:
            if (s==staff and up==above and b==end and k+1<len(m) and m[k+1] is start
                    and m.find('print') is not None and
                    start.find('.//octave-shift').get('number') == stop.find('.//octave-shift').get('number')):
                m.remove(start)
                m.remove(stop)
                break


def _notation(e):
    marks = e.find('notations')
    return ET.SubElement(e,'notations') if marks is None else marks


def _tie(n, kind, add):
    elem = n.elem
    marks = _notation(elem)
    if add:
        at = list(elem).index(elem.find('duration'))+1
        if kind=='start' and elem.find('tie') is not None:
            at += 1
        elem.insert(at,ET.Element('tie',type=kind))
        marks.insert(0,ET.Element('tied',type=kind))
    else:
        for owner,name in ((elem,'tie'),(marks,'tied')):
            for tag in owner.findall(f"{name}[@type='{kind}']"):
                owner.remove(tag)
    if not len(marks):
        elem.remove(marks)


def _center(img, row, n, guess, clefs, shifts, minimum=0):
    """Use the clef to test the actual head, not the model's loose bounding box."""
    if (n.staff not in clefs or n.staff in shifts or
            n.elem.findtext('type') in ('half','whole','breve') or not n.length):
        return
    s = row['space']
    step = n.elem.findtext('pitch/step')
    octave = int(n.elem.findtext('pitch/octave'))
    scale = 7*octave+'CDEFGAB'.index(step)-clefs[n.staff]
    y = (row['bottom'] if n.staff==row['staves'] else row['top']+4*s)-.5*s*scale
    x = max(int(guess), round(minimum+.8*s))
    pad = round(s)
    x0,x1 = max(0,x-round(2.5*s),round(minimum)-pad),min(img.shape[1],x+round(2.5*s))
    y0,y1 = round(y)-pad,round(y)+pad+1
    if y0<0 or y1>len(img) or x1-x0<2*pad+1:
        return
    block = img[y0:y1,x0:x1]
    ay,ax = np.mgrid[-pad:pad+1,-pad:pad+1]/s
    half = np.clip((1 - ((ax-.25*ay)/.65)**2 - (ay/.49)**2)*4,0,1)
    tpl = np.uint8(255*(1-half))
    score = cv2.matchTemplate(block,tpl,cv2.TM_CCOEFF_NORMED)[0]
    dist = abs(np.arange(len(score))+x0+pad-x)/s
    j = int(np.argmax(score-.1*dist))
    if score[j]>.52 and dist[j]<1.72:
        return x0+pad+j, round(y)


def _arc(image, a, b, space, side):
    """Measure ink above or below adjacent heads, excluding rules and stems."""
    xa, y = a
    xb, _ = b
    margin = round(.61*space)
    x0, x1 = xa+margin, xb-margin
    if x1-x0 < .48*space or x1-x0>9*space:
        return
    band = y+side*np.arange(round(.47*space),round(1.43*space))
    if not len(band) or band.min()<0 or band.max()>=len(image):
        return
    guide = image[band] < 173
    ink = guide[:,x0:x1].copy()
    ink[guide.mean(axis=1)>.53,:] = False
    ink[:,ink.mean(axis=0)>.75] = False
    return float(ink.any(axis=0).mean())


def _proof_ties(doc, centers, by_id, rows, image, bars, changes):
    chords = defaultdict(list)
    slurs = defaultdict(list)
    for group in doc.by_bar:
        for n in group:
            if n.rest or not n.length:
                continue
            chords[n.anchor].append(n)
            for el in n.elem.findall('notations/slur'):
                slurs[n.staff,el.get('number','1')].append((n,el))
    for events in slurs.values():
        prev = None
        for n,el in events:
            if el.get('type')=='start':
                prev = (n, el)
                continue
            if not prev or el.get('type')!='stop':
                prev = None
                continue
            first, mark = prev
            prev = None
            a,b = chords[first.anchor],chords[n.anchor]
            common = [(u,v) for u in a for v in b if u.name==v.name and u.staff==v.staff]
            if len(common)!=1 or not (len(a)!=len(b) or first.voice!=n.voice):
                continue
            u,v = common[0]
            if (u.tied_out or v.tied_in or u.uid not in centers or v.uid not in centers or
                    not ((u.bar==v.bar and u.start+u.length==v.start) or
                         (u.bar+1==v.bar and u.start+u.length==doc.spans[u.bar] and v.start==0))):
                continue
            i,j = by_id[u.uid]['row'],by_id[v.uid]['row']
            if j==i:
                measures = [_arc(image(i),centers[u.uid],centers[v.uid],rows[i]['space'],side)
                            for side in (-1,1)]
            elif j==i+1 and u.midi==first.midi==n.midi:
                x,y = centers[u.uid]
                # A courtesy meter can extend the staff well beyond the bar.
                # The tie ends at the last physical barline, before the meter.
                edge = rows[i]['right']
                if rows[i].get('bars') and x < rows[i]['bars'][-1] <= edge:
                    edge = rows[i]['bars'][-1]
                measures = [_arc(image(i),(x,y),(edge,y),rows[i]['space'],side)
                            for side in (-1,1)]
            else:
                continue
            if max((q or 0 for q in measures), default=0) < .5:
                bars[u.bar]['issues'].append('同音连线待核对')
                continue
            for src,tag,target,kind in ((first,mark,u,'start'),(n,el,v,'stop')):
                owner = src.elem.find('notations')
                owner.remove(tag)
                if not len(owner):
                    src.elem.remove(owner)
                _tie(target,kind,True)
            changes.append(dict(kind='tie',bar=u.bar+1))
    # A dyad can restate one note under a sustained upper voice (or vice versa).
    # Remove a redundant tie only when its entire outer corridor is blank AND
    # the opposite note has a clear arc. Never extrapolate over a line break.
    doc._ties = None
    edges = doc.tie_edges()[1]
    for pair in chords.values():
        if len(pair)!=2 or any(n.uid not in edges or n.uid not in centers for n in pair):
            continue
        lo,hi = sorted(pair, key=lambda n:n.midi)
        ends = [edges[lo.uid],edges[hi.uid]]
        if (ends[0].anchor!=ends[1].anchor or len(chords[ends[0].anchor])!=2
                or any(v.uid not in centers for v in ends)
                or len({by_id[n.uid]['row'] for n in [*pair,*ends]})!=1):
            continue
        i = by_id[lo.uid]['row']
        s = rows[i]['space']
        if (centers[lo.uid][1]-centers[hi.uid][1] < 2*s or
                centers[ends[0].uid][0]-centers[lo.uid][0] < 3.5*s):
            continue
        coverage = [_arc(image(i),centers[u.uid],centers[v.uid],s,side)
                    for u,v,side in zip((lo,hi),ends,(1,-1))]
        if None not in coverage and min(coverage)==0 and max(coverage)>.67:
            which = coverage.index(0)
            u,v = (lo,hi)[which],ends[which]
            _tie(u,'start',False)
            _tie(v,'stop',False)
            changes.append(dict(kind='reattack',bar=u.bar+1))


def _slashed(image, row, entry):
    """Look for an actual angled slash crossing the stem of an existing grace."""
    s = row['space']
    if s < 8 or row.get('weak') or 'x' not in entry:
        return False
    x,y = entry['x'],entry['y']
    x0,x1 = max(0,round(x-2*s)),round(x+2.5*s)
    y0,y1 = max(0,round(y-3.7*s)),round(y+1.9*s)
    ink = np.uint8(image[y0:y1,x0:x1]<185)
    if not ink.size:
        return False
    stems = cv2.morphologyEx(ink,cv2.MORPH_OPEN,np.ones((round(1.9*s),1),np.uint8))
    _,_,boxes,_ = cv2.connectedComponentsWithStats(stems)
    found = [(a+w/2,b,h) for a,b,w,h,_ in boxes[1:] if w<=.26*s and 2.05*s<h<3*s
             and abs(x0+a-x)<1.2*s and abs(y0+b+h-y)<1.35*s]
    if len(found)!=1:
        return False
    cx,cy,h = found[0]
    left = np.arange(-round(.45*s),-1)
    right = np.arange(round(.24*s),round(.78*s))
    delta = np.r_[left,right]
    cols = round(cx)+delta
    if min(cols)<0 or max(cols)>=ink.shape[1]:
        return False
    best = 0
    for height in np.arange(.37*h,.61*h,.5):
        for slope in (.51,.62,.73):
            path = np.rint(cy+height-slope*delta).astype(int)
            if min(path)<3 or max(path)>=len(ink)-3:
                continue
            hits = ink[path,cols]
            if min(hits[:len(left)].mean(),hits[len(left):].mean())<.68:
                continue
            guards = (ink[path-3,cols].mean()+ink[path+3,cols].mean())/2
            best = max(best,hits.mean()-.6*guards)
    return best>.60


def _accents(image, row):
    """Accept a compact, isolated > with two straight arms outside the staff."""
    space = row['space']
    if space < 8 or row.get('weak') or row.get('skip'):
        return
    for side,lo,hi in ((-1,0,row['top']), (1,row['bottom'],len(image))):
        if hi-lo < space:
            continue
        ink = np.uint8(image[lo:hi] < 170)
        _,labels,stats,_ = cv2.connectedComponentsWithStats(ink)
        for index,(x,y,w,h,area) in enumerate(stats[1:],1):
            if (not 1.1*space <= w <= 1.8*space or not .64*space <= h <= 1.14*space or
                    not 1.27 < w/h < 2 or not .27 < area/(w*h) < .57 or
                    y<=0 or y+h>=hi-lo or x<row['left']+4*space):
                continue
            mask = labels[y:y+h,x:x+w]==index
            # The wide side is open and the right tip is centred. This
            # excludes numerals, slurs, wedge dynamics and isolated heads.
            yy,xx = np.nonzero(mask)
            u,v = (xx+.5)/w,(yy+.5)/h
            if (np.mean(abs(abs(v-.5)-.4*(1-u)))>.092 or
                    np.any((u<.35) & (abs(v-.5)<.12)) or
                    min(np.sum((u<.3)&(v<.3)),np.sum((u<.3)&(v>.7))) < .08*area or
                    not np.any((u>.88) & (abs(v-.5)<.14))):
                continue
            yield side, float(x+w/2), float(y+lo+h/2)


def proof(xml, work, rows, bars, notes):
    @lru_cache(maxsize=3)
    def image(i):
        data = (work/rows[i]['file']).read_bytes()
        return cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_GRAYSCALE)

    doc = Notation(xml)
    doc.notes = {n.uid:n for group in doc.by_bar for n in group}
    by_id = {n['uid']:n for n in notes}
    changes = []
    _shifts(doc,by_id,rows,image,bars,changes)
    accents = {i:list(_accents(image(i),row)) for i,row in enumerate(rows)}
    near = defaultdict(list)
    for uid,entry in by_id.items():
        i = entry['row']
        r = rows[i]
        if 'x' not in entry:
            continue
        for side,x,y in accents[i]:
            staff = 1 if side<0 else r['staves']
            if entry['staff']==staff and abs(entry['x']-x)<1.7*r['space']:
                near[i,side,x,y].append(uid)
    clefs, shifts, centers = {},set(),{}
    chords = defaultdict(list)
    need = {doc.notes[k].anchor for group in near.values() for k in group}
    for group in doc.by_bar:
        for n in group:
            if not n.rest:
                chords[n.anchor].append(n)
                grace = n.elem.find('grace')
                if grace is not None and 'slash' not in grace.attrib and n.elem.findtext('type')=='eighth':
                    ref = by_id[n.uid]
                    if _slashed(image(ref['row']),rows[ref['row']],ref):
                        grace.set('slash','yes')
                        changes.append(dict(kind='grace',bar=n.bar+1))
                if n.tied_in or n.tied_out or n.elem.find('notations/slur') is not None:
                    need.add(n.anchor)
    prior = {}
    for m in doc.bars:
        for el in m:
            if el.tag=='attributes':
                for clef in el.findall('clef'):
                    index = int(clef.get('number','1'))
                    line = int(clef.findtext('line','0'))
                    base = {'G':32,'C':28,'F':24}.get(clef.findtext('sign'))
                    if base and line and clef.find('clef-octave-change') is None:
                        clefs[index] = base-(line-1)*2
                    else:
                        clefs.pop(index,None)
            elif el.tag=='direction':
                for shift in el.findall('direction-type/octave-shift'):
                    staff = int(el.findtext('staff','1'))
                    if shift.get('type')=='stop':
                        shifts.discard(staff)
                    else:
                        shifts.add(staff)
            elif el.tag=='note':
                n = doc.notes[int(el.get(UID))]
                entry = by_id.get(n.uid)
                if n.anchor not in need or not entry or 'x' not in entry:
                    continue
                i = entry['row']
                # The model can point at the same head twice across a short
                # tie. Search to its right only for consecutive identical
                # pitches in this staff/voice, never across system breaks.
                key = (i,n.staff,n.voice,n.name)
                limit = 0
                if key in prior:
                    last,point = prior[key]
                    if last.bar==n.bar and last.start+last.length==n.start:
                        limit = point[0]+1.24*rows[i]['space']
                center = _center(image(i),rows[i],n,entry['x'],clefs,shifts,limit)
                if center:
                    centers[n.uid] = center
                    prior[key] = n,center
    _proof_ties(doc,centers,by_id,rows,image,bars,changes)
    for (i,side,x,y),ids in near.items():
        s = rows[i]['space']
        candidates = [doc.notes[k] for k in ids if k in centers and
                      abs(centers[k][0]-x)<.42*s and 1.02*s<side*(y-centers[k][1])<2.15*s]
        if len(candidates)!=1:
            continue
        n = candidates[0]
        chord = chords[n.anchor]
        if n.tied_in or any(a.elem.find('notations/articulations') is not None for a in chord):
            continue
        mark = ET.SubElement(_notation(doc.notes[n.anchor].elem),'articulations')
        ET.SubElement(mark,'accent',placement='below' if side>0 else 'above')
        changes.append(dict(kind='accent',bar=n.bar+1))
    for chord in chords.values():
        marks = [m for n in chord for m in n.elem.findall('notations/arpeggiate')]
        if len(marks)==1:
            for n in chord:
                if n.elem.find('notations/arpeggiate') is None:
                    _notation(n.elem).append(deepcopy(marks[0]))
        for n in chord:
            by_id[n.uid]['attack'] = bool(n.length and not n.tied_in)
    for el in xml.findall('part/measure/note'):
        el.attrib.pop(UID,None)
    image.cache_clear()
    return changes
