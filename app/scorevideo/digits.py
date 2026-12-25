"""Conservative, optional recognition of *printed* fingering numbers.

No hand inference and no hand labels. A digit has to match a repeated typeface,
be outside the staff and belong to one unique onset. Never consume time
signatures, bar numbers, tuplets or an incomplete stack over a chord.
"""
from collections import defaultdict
import xml.etree.ElementTree as ET

import cv2
import numpy as np

from .glyphs import _alphabet,_normal


def _read(image,row):
    s=row['space']
    if s<6 or not len(_alphabet()):return []
    ink=255-image
    mask=(ink>95).astype(np.uint8)
    _,labels,stats,_=cv2.connectedComponentsWithStats(mask)
    found=[]
    for i,(x,y,w,h,size) in enumerate(stats[1:],1):
        if (not max(8,.76*s)<=h<=1.78*s or not .22<=w/h<=1.04
                or not .14<=size/(h*w)<=.8 or x<row['left']+4*s or x+w>row['right']
                or y<1 or y+h>=len(image)-1):continue
        if y+h<row['top']-.14*s:where='above'
        elif y>row['bottom']+.14*s:where='below'
        else:continue
        # Neighbouring horizontal text and multi-digit labels are excluded.
        side=round(.36*s)
        if mask[y:y+h,x-side:x].sum()+mask[y:y+h,x+w:x+w+side].sum()>h*.28:continue
        crop=ink[y:y+h,x:x+w]
        shape=np.where(labels[y:y+h,x:x+w]==i,crop,0).astype(np.uint8)
        scores=(_alphabet()@_normal(shape)).max(axis=0)
        best=int(np.argmax(scores))
        if (best not in range(1,6) or scores[best]<.825
                or scores[best]-np.partition(scores,-2)[-2]<.039):continue
        found.append(dict(digit=best,x=float(x+w/2),y=float(y+h/2),height=int(h),
                          placement=where,similarity=round(float(scores[best]),4)))
    return found


def _map(digits,notes,row,blocked):
    grouped=defaultdict(list)
    for n in notes:
        if n['attack'] and 'x' in n and n['bar'] not in blocked:
            grouped[n['q'],n['staff']].append(n)
    s=row['space']
    mapped=defaultdict(list)
    for d in digits:
        wanted=(1 if d['placement']=='above' else row['staves'])
        near=sorted((min(abs(d['x']-n['x']) for n in g),k)
                    for k,g in grouped.items() if k[1]==wanted)
        if not near or near[0][0]>.86*s:continue
        if len(near)>1 and near[1][0]-near[0][0]<.43*s:continue
        mapped[near[0][1]].append(d)
    found=[]
    for k,stack in mapped.items():
        group=grouped[k]
        if len(group)!=len(stack) or len({v['digit'] for v in stack})!=len(stack):continue
        if len({v['placement'] for v in stack})>1 or len({n['voice'] for n in group})>1:continue
        if max(d['x'] for d in stack)-min(d['x'] for d in stack)>.44*s:continue
        for d,n in zip(sorted(stack,key=lambda v:v['y']),sorted(group,key=lambda m:-m['midi'])):
            if abs(d['y']-n['y'])>10*s:continue
            found.append(dict(d,uid=n['uid'],midi=n['midi'],bar=n['bar'],row=n['row'],source='printed'))
    return found


def candidates(work,rows,notes,xml):
    by_row=defaultdict(list)
    for n in notes:by_row[n['row']].append(n)
    bars=xml.findall('part/measure')
    # Triplet indices and isolated finger labels are easily confused.
    blocked={i for i,b in enumerate(bars,1) if b.find('.//tuplet') is not None
             or b.find('.//time-modification') is not None}
    marked=[]
    for j,source in enumerate(rows):
        if j not in by_row or source['space']<6 or source.get('weak'):continue
        raw=(work/source['file']).read_bytes()
        img=cv2.imdecode(np.frombuffer(raw,np.uint8),0)
        digits=_read(img,source)
        if len(digits)<3:continue
        height=float(np.median([d['height'] for d in digits]))
        digits=[v for v in digits if abs(height-v['height'])<=max(1,height*.17)]
        found=_map(digits,by_row[j],source,blocked)
        if len(found)>=3 and len({v['digit'] for v in found})>=2:marked.extend(found)
    elements=xml.findall('part/measure/note')
    for item in marked:
        n=elements[item['uid']]
        notation=n.find('notations')
        if notation is None:notation=ET.SubElement(n,'notations')
        technical=notation.find('technical')
        if technical is None:technical=ET.SubElement(notation,'technical')
        ET.SubElement(technical,'fingering',placement=item['placement']).text=str(item['digit'])
    return marked
