"""Compare native-time visual attacks to existing, independent MIDI references."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

import numpy as np

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'app'),str(ROOT/'tests/vision')]
from waterfall_fixture import draw,reference
from vision.scene import inspect_video
from waterfall.tracker import extract
from waterfall.alignment import assign

# Use the reference to disambiguate the cropped and camera grids only.
# All attack times are still measured from the video, without fitting an
# evaluation offset. The last two performances are separate from tuning.
CASES=[
    ('clean',None,{},False),
    ('partial',None,dict(width=832,fps=24,partial=True,mono=True,mirror=True,score=True),True),
    ('glow',None,dict(fps=60,glow=True,vfr=True,physical=True,mirror=True),False),
    ('tempo',None,dict(variable=True),False),
    ('mixed',0,dict(fps=60,mixed=True,lead=0.),False),
    ('overlay',0,dict(fps=60,width=1280,speed=185,overlay=True,lead=0.),True),
    ('unseen1',1,dict(width=768,fps=25,speed=119,physical=True,score=True,glow=True,lead=1.23),False),
    ('unseen2',2,dict(width=1280,fps=30,speed=230,mono=True,mirror=True,lead=.15),False),
]


def metric(expected,detected):
    # Independent ordered one-to-one matching. Both a miss and a false positive
    # are counted if the correct pitch lies outside the 50 ms onset tolerance.
    def keyed(seq):
        table=defaultdict(list)
        for note in seq:table[note['midi']].append(note)
        return table
    truth,found=map(keyed,(expected,detected))
    error,release=[],[]
    for pitch,observations in truth.items():
        group=found[pitch]
        i=0
        for ref in observations:
            t=ref['onset_s']
            while i<len(group) and group[i]['onset_s']<t-.05:
                i+=1
            if i<len(group) and group[i]['onset_s']<=t+.05:
                error.append(abs(t-group[i]['onset_s']))
                release.append(abs(ref['offset_s']-group[i]['offset_s']))
                i+=1
    n=len(error)
    def quantile(values,q):
        return round(1000*float(np.percentile(values,q)),2) if values else None
    return dict(reference=len(expected),detected=len(detected),matched=n,
                missed=len(expected)-n,extra=len(detected)-n,
                precision=round(n/max(1,len(detected)),6),recall=round(n/len(expected),6),
                f1=round(2*n/(len(expected)+len(detected)),6),
                median_ms=quantile(error,50),p95_ms=quantile(error,95),
                end_median_ms=quantile(release,50))


def run(work):
    files=sorted((ROOT/'tests/vision/samples').glob('*.mid'))
    results=[]
    for name,sample,opts,assist in CASES:
        path=work/(name+'.mkv')
        midi=ROOT/'tests/春日小练习.mid' if sample is None else files[sample]
        if not path.exists():
            draw(path,midi=midi,**opts)
        source=reference(midi)
        shift=opts.get('lead',.8)
        truth=[dict(e,onset_s=e['onset_s']+shift,offset_s=e['offset_s']+shift) for e in source]
        start=time.perf_counter()
        scene=inspect_video(path)
        audio=source if assist else []
        events=[]
        if scene.boards:
            groups=extract(path,scene,lambda _:None,audio=audio)
            for (_,_,board),(rows,stats) in zip(scene.boards,groups):
                events.extend(assign(board,rows,audio)[0])
        row=dict(case=name,assisted_grid=assist,hands=scene.info['hands']['status'],
                 elapsed_s=round(time.perf_counter()-start,3),**metric(truth,events))
        print(name,row,flush=True)
        results.append(row)
    return results


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--work',type=Path,help='Optional existing local fixture directory')
    parser.add_argument('--json',type=Path)
    opt=parser.parse_args()
    with TemporaryDirectory(dir=ROOT/'.build',prefix='waterfall-') as temp:
        rows=run(opt.work or Path(temp))
    if opt.json:
        opt.json.parent.mkdir(parents=True,exist_ok=True)
        opt.json.write_text(json.dumps(rows,indent=2,ensure_ascii=False),encoding='utf8')
    assert all(r['f1']>=.98 for r in rows),rows
    assert all(r['hands']==('detected' if r['case'] in ('mixed','overlay') else 'absent') for r in rows)
