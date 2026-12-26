"""Offline, repeatable localization controls. All derived videos live in a temporary folder."""
from pathlib import Path
import json
import csv
import subprocess
import sys
import tempfile
import time

import cv2
import numpy as np
import torch

ROOT=Path(__file__).resolve().parents[2]
SAMPLES=Path(__file__).resolve().parent/'samples'
sys.path.insert(0,str(ROOT/'app'))
sys.path.insert(1,str(Path(__file__).resolve().parent))
from engine import executable,NO_WINDOW
from fusion.matching import performance
from fusion.alignment import align
from fusion.confidence import classify
from fusion.correction import differences
from vision.calibration import Unusable
from vision.localize import Localizer
from vision.video import camera_at,FPS
from vision.pianolite import infer,decode,valid_ranges

FFMPEG=executable('ffmpeg')
DEVICE='cuda' if torch.cuda.is_available() else 'cpu'
torch.set_num_threads(4)

def video(src,target,filters):
    cmd=[FFMPEG,'-v','error','-nostdin','-threads','3','-i',str(src),
         '-vf',filters,'-an','-c:v','libx264','-preset','ultrafast',
         '-threads','4','-crf','14',str(target)]
    subprocess.run(cmd,check=True,creationflags=NO_WINDOW,timeout=120)
    return target


def find(src,seconds,midi):
    trainer=Localizer(src,seconds,audio=performance(midi),device=DEVICE)
    cal,_=trainer.resolve()
    return trainer,cal


def check_keys(cal,truth,offset=0,mirror=False):
    points=np.array(cal['corners'],float)
    expected=np.array(truth,float)
    expected[:,0]-=offset
    if mirror: expected[:,0]=cal['width']-1-expected[:,0]
    # Compare the centres of white keys, in white-key widths. A one-key or
    # octave translation must fail even if a proposed keyboard looks plausible.
    gap=abs(expected[1,0]-expected[0,0])/52
    err=np.abs(points-expected).max(axis=0)
    assert err[0]<gap*.79 and err[1]<gap*.7, (np.round(err,1),cal['corners'],cal.get('pilot'))
    return round(float(err[0]/gap),2)


def analyze(trainer,cal,ref=None):
    p,f,good=infer(trainer.src,cal,DEVICE,lambda _:None,trainer.seconds,trainer.net)
    visual=decode(p,f,good)
    info,pairs,trusted=align(trainer.audio,visual,good,None)
    notes=classify(trainer.audio,pairs,trusted,info,p,f,good)
    for n in notes:n['score']=None
    diff=differences(notes,visual,info,trusted)
    for n in visual+diff+[n for n in notes if n['finger'] or n['hand']]:
        t=n['video_s'] if 'video_s' in n else n['onset_s']
        assert good[round(t*FPS),n['midi']-21],n
    invisible={n['input_id'] for n in notes if n['reason']=='out_of_view'}
    assert not invisible.intersection(n['input_id'] for n in diff)
    results={'matches':info['matched'],'fingers':sum(bool(n['finger']) for n in notes),
             'unseen':len(invisible),'valid':valid_ranges(good)[:8]}
    if ref:
        from verify_results import compare
        with ref.open(encoding='utf-8-sig') as stream:
            manual=[dict(onset_s=float(r['onset']),offset_s=float(r['key_offset']),midi=int(r['note']),
                         hand=r['hand'],finger=int(r['finger'])) for r in csv.DictReader(stream,delimiter='\t')]
        pairs=compare(manual,notes)
        labeled=[(manual[i],notes[j]) for i,j in pairs if notes[j]['finger']]
        results.update(reference=len(manual),compared=len(labeled),
                       correct=sum((v['hand'],v['finger'])==(n['hand'],n['finger']) for v,n in labeled))
    if ref and ref.name.startswith('2024-04-08'):
        for shift in (-12,12):
            wrong=[dict(a,midi=a['midi']+shift) for a in trainer.audio]
            try:
                align(wrong,visual,good)
            except Unusable:
                continue
            raise AssertionError(f'accepted a mismatched performance transposed by {shift}')
    return results


def split_control(tmp,src):
    """Top is a frozen decoy. Only the bottom keyboard plays the MIDI."""
    from vision.cloud import VisionCloud,_bands
    from responses import Settings
    from test_responses import Mock
    part=tmp/'split.mp4'
    filters=('[0:v]crop=iw:470:0:330,split=2[a][b];'
             '[a]trim=end_frame=1,tpad=stop_mode=clone:stop_duration=20,pad=iw:620:0:0[top];'
             '[top][b]vstack=inputs=2:shortest=1')
    subprocess.run([FFMPEG,'-v','error','-nostdin','-threads','3','-i',str(src),
                    '-filter_complex',filters,'-an','-c:v','libx264','-preset','ultrafast',
                    '-threads','4','-crf','14',str(part)],check=True,creationflags=NO_WINDOW,timeout=120)
    trainer=Localizer(part,18,audio=performance(src.with_suffix('.mid')),device=DEVICE)
    sample=trainer.samples([0.,4.,8.])
    decoy=trainer._in_box(sample,(0,30,1920,395))
    actual=trainer._in_box(sample,(0,650,1920,1015))
    assert decoy and actual
    counts=[]
    for options,a,b,pick in [(decoy,735,915,1),(actual,115,295,0)]:
        spans=_bands(sample,options)
        first=min(x[0] for x in spans)
        last=max(x[1] for x in spans)
        def pos(y):return round(1000*(y-first)/(last-first))
        with Mock() as mock:
            mock.answer=dict(scene='physical',boxes=[[45,pos(a),955,pos(b)]])
            cfg=Settings(endpoint=mock.url,model='test-only',auth='none')
            trainer.cloud=VisionCloud({},lambda _:None,cfg,cache=tmp/'cache',refresh=True)
            cal=trainer.select(sample,options)
            assert len(mock.bodies)==1 and cal['pilot']['selected']==pick
            assert np.mean(np.asarray(cal['corners'])[:,1])>700
            assert bool(trainer.cloud.summary.get('region_validated'))==bool(pick)
            counts.append(cal['pilot']['other_counts'])
    return {'case':'split-screen loopback','counts':counts}


def run(tmp):
    results=[]
    failures=[]
    files=sorted(SAMPLES.glob('*.mp4'))
    assert len(files)==3
    if '--split' in sys.argv:
        print(split_control(tmp,files[0]),flush=True)
        print('PASS')
        return
    for i,src in enumerate(files):
        meta=json.loads(src.with_suffix('.json').read_text('utf8'))
        midi=src.with_suffix('.mid')
        length=json.loads((SAMPLES/'metadata.json').read_text('utf8'))[src.stem]['length']
        corners=meta['corners']
        left=np.mean([corners[0][0],corners[3][0]])
        width=np.mean([corners[1][0],corners[2][0]])-left
        for case,a,b,mirror in [('full',0,52,False),('left',4,52,False),('both',5,47,False),
                                ('mirror',5,47,True),('narrow',9,41,False)]:
            if '--case' in sys.argv and case!=sys.argv[sys.argv.index('--case')+1]:continue
            row={'video':src.stem,'case':case}
            t=time.monotonic()
            try:
                offset=0
                if case=='full':
                    part=src
                else:
                    offset=int(round((left+a*width/52)*.5))*2
                    pixels=int(round((b-a)*width/104))*2
                    transform=f'crop={pixels}:ih:{offset}:0'+(',hflip' if mirror else '')
                    part=video(src,tmp/f'{i}-{case}.mp4',transform)
                trainer,cal=find(part,length,midi)
                row.update(white=cal.get('white_range',[21,108]),
                           placements=cal.get('pilot',{}).get('layouts',1),
                           error=check_keys(cal,corners,offset,mirror))
                if '--infer' in sys.argv or (i==0 and case=='narrow'):
                    row.update(analyze(trainer,cal,src.with_suffix('.tsv')))
                row['outcome']='accepted'
            except Unusable as exc:
                row.update(outcome='abstained',reason=str(exc))
                if case=='full':failures.append(row)
            except Exception as exc:
                row.update(outcome='error',reason=repr(exc))
                failures.append(row)
            row['seconds']=round(time.monotonic()-t,1)
            results.append(row)
            print(row,flush=True)
    if '--case' not in sys.argv:
        # Move the piano vertically for the middle third, keeping timing intact.
        src=files[0]
        steps="pad=iw:ih+240:0:120,crop=iw:ih-240:0:if(between(t\\,6\\,12)\\,0\\,120)"
        changed=video(src,tmp/'cuts.mp4',steps)
        trainer,cal=find(changed,18,src.with_suffix('.mid'))
        assert len(cal['segments'])==3,cal
        corners=np.array(json.loads(src.with_suffix('.json').read_text('utf8'))['corners'])
        for t,y in [(2,0),(8,120),(15,0)]:
            check_keys(camera_at(cal,t),corners+[0,y])
        cuts={'video':src.stem,'case':'repeated camera','shots':len(cal['segments']),**analyze(trainer,cal)}
        print(cuts,flush=True)
        results.append(cuts)
        dark=video(src,tmp/'dark.mp4','drawbox=color=black:t=fill')
        try:
            find(dark,18,src.with_suffix('.mid'))
        except Unusable:
            print('No keyboard rejected',flush=True)
        else:
            raise AssertionError('Black frames accepted')
    if '--out' in sys.argv:
        Path(sys.argv[sys.argv.index('--out')+1]).write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf8')
    assert not failures,failures
    print('PASS',flush=True)

if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=ROOT/'.build') as folder:
        run(Path(folder))
