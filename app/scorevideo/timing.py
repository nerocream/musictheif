"""Attach only a clearly printed quarter-note metronome mark to the page.

Video cursors are evidence of when a bar was on screen, not a metronome.
The timing of a validated performance is kept separate from printed directions.
"""
from collections import defaultdict
import xml.etree.ElementTree as ET
import cv2
import numpy as np


def _bpm(pic,top,space):
    # Compression can join neighbouring digits or the two strokes of '='.
    # Recheck those components at other ink thresholds, never vote on crops
    # which disagree about tempo.
    initial=_at_threshold(pic,top,space,95)
    if initial:return initial
    votes=[_at_threshold(pic,top,space,k) for k in (108,115,133,150)]
    values={x for x in votes if x}
    if len(values)==1 and sum(bool(x) for x in votes)>=2:return values.pop()


def _at_threshold(pic,top,space,limit):
    from .glyphs import _normal,_alphabet
    fonts=[f for f in (_alphabet(True),_alphabet()) if f.size]
    if not fonts:return
    alphabet=np.concatenate(fonts)
    ink=255-pic[:max(1,top-1),:pic.shape[1]//2]
    _,labels,stats,_=cv2.connectedComponentsWithStats((ink>limit).astype(np.uint8))
    components=[tuple(map(int,s[:4])) for s in stats[1:]]
    # Look for a compact equals sign between a filled quarter note and 2-3
    # digits. Never read an isolated number, a dotted unit or text as tempo.
    lines=[(x,y,w,h) for x,y,w,h in components if .6*space<=w<=2.3*space and h<.5*space and w>2*h]
    for x,y,w,h in lines:
        equal=next((b for b in lines if abs(b[0]-x)<.26*space and abs(b[2]-w)<.25*space
                    and .33*space<=b[1]-y<=1.03*space),None)
        if not equal:continue
        symbols=[a for a in components if .58*space<a[2]<1.65*space and 1.82*space<a[3]<3.4*space
                 and .26*space<x-a[0]-a[2]<1.4*space and a[1]<y<a[1]+a[3]]
        if len(symbols)!=1:continue
        sx,sy,sw,sh=symbols[0]
        stem=ink[sy:sy+sh,sx:sx+sw]>limit
        if (stem[:sh//2,:sw//2].mean()>.14 or stem[-sh//3:].mean()<.34
                or stem[:,sw//2:].mean(axis=0).max()<.75):continue
        if (ink[sy:sy+sh+2,sx+sw:x]>105).sum()>max(1,.05*space**2):continue
        pieces=sorted((a,b,ww,hh,i) for i,(a,b,ww,hh) in enumerate(components,1)
                      if a>x+w and a-x<8*space and 1.05*space<hh<2.37*space
                      and .24<ww/hh<1.12 and abs(b+hh/2-y)<.66*space)
        if len(pieces) not in (2,3) or pieces[0][0]-x-w>1.6*space:continue
        if any(q[0]-p[0]-p[2]>.68*space for p,q in zip(pieces,pieces[1:])):continue
        digits=[]
        for a,b,ww,hh,i in pieces:
            crop=ink[b:b+hh,a:a+ww]
            shape=np.where(labels[b:b+hh,a:a+ww]==i,crop,0).astype(np.uint8)
            scores=(alphabet@_normal(shape)).max(axis=0)
            best=int(scores.argmax())
            if scores[best]<.854:break
            if scores[best]-np.partition(scores,-2)[-2]<.027:
                # Compression may join the narrow aperture of a 6 or 9.
                # Require a persistent counter in the correct half of the
                # glyph before accepting a near-tie with 8 or 0.
                if best not in (6,9) or scores[best]<.90:break
                agrees=0
                for threshold in (90,116,138,155):
                    paper=(np.pad(shape,1)<threshold).astype(np.uint8)
                    _,_,regions,centers=cv2.connectedComponentsWithStats(paper,connectivity=4)
                    holes=[(pos[1]-1)/hh for pos,r in zip(centers[2:],regions[2:])
                           if r[-1]>=max(2.,.036*ww*hh)]
                    if len(holes)==1 and (holes[0]>.59 if best==6 else holes[0]<.40):
                        agrees+=1
                if agrees<(2 if scores[best]>=.92 else 3):break
            digits.append(str(best))
        if len(digits)==len(pieces) and 24<=int(''.join(digits))<=280:
            return int(''.join(digits))


def printed(work,rows,xml):
    if xml.find('.//sound[@tempo]') is not None or not rows or rows[0].get('skip'):return
    source=rows[0]
    image=cv2.imdecode(np.frombuffer((work/source['file']).read_bytes(),np.uint8),0)
    tempo=_bpm(image,source['top'],source['space'])
    if not tempo:return
    first=xml.find('part/measure')
    direction=ET.Element('direction',placement='above')
    metro=ET.SubElement(ET.SubElement(direction,'direction-type'),'metronome')
    ET.SubElement(metro,'beat-unit').text='quarter'
    ET.SubElement(metro,'per-minute').text=str(tempo)
    ET.SubElement(direction,'sound',tempo=str(tempo))
    first.insert(next((i for i,item in enumerate(first) if item.tag in ('direction','note','forward')),0),direction)
    return tempo


def cursor_times(rows,bars,notes):
    by_bar=defaultdict(list)
    for n in notes:
        if n.get('x') is not None:by_bar[n['bar']].append(n['x'])
    for b in bars:
        r=rows[b['row']]
        xs=by_bar[b['number']]
        markers=r['cursors']
        if len(markers)<3 or not xs:continue
        lines=r['bars']
        a=max((k for k in lines if k<min(xs)),default=0)
        z=min((k for k in lines if k>max(xs)),default=r['width'])
        if z-a>r['width']*.78 and r.get('first_bar')!=r.get('last_bar'):continue
        ranges=[]
        for t,pos in markers:
            if not a<=pos*r['width']<z:continue
            if not ranges or t-ranges[-1][1]>1.25 or pos<ranges[-1][2]-.045:
                ranges.append([t,t,pos])
            else:ranges[-1][1:]=[t,pos]
        if ranges:b['cursor_s']=[[t,u] for t,u,_ in ranges]
