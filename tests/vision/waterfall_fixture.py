"""Silent test visualizations of the repository's existing, paired reference files.

Pass --audio only for a local copy of the supplied matching track. Never render
or synthesize new music. The drawn coordinate model is independent of the reader.
"""
from collections import defaultdict,deque
from contextlib import nullcontext
from pathlib import Path
import argparse
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from fixture_encoder import fixture_encoder

import cv2
import mido
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT/'app'))
from engine import NO_WINDOW


def reference(path):
    opened,events = defaultdict(deque),[]
    seconds = 0.
    for m in mido.MidiFile(path):
        seconds += m.time
        if m.type=='note_on' and m.velocity:
            item = dict(midi=m.note,onset_s=seconds,velocity=m.velocity,input_id=len(events))
            opened[m.note].append(item)
            events.append(item)
        elif m.type in ('note_off','note_on') and opened[m.note]:
            opened[m.note].popleft()['offset_s'] = seconds
    return [e for e in events if 'offset_s' in e]


def draw(path,*,midi=None,fps=30,width=960,lead=.8,partial=False,mirror=False,score=False,
         mono=False,mixed=False,audio=False,duration=None,glow=False,vfr=False,
         speed=150,physical=False,begin=0.,wrong=False,overlay=False,variable=False,decorated=False):
    sample = sorted((ROOT/'tests/vision/samples').glob('*.mid'))[0]
    source = midi or (sample if mixed or overlay else ROOT/'tests/春日小练习.mid')
    truth = reference(source)
    clip = source.with_suffix('.mp4')
    w,h = width,round(width*9/32)*2
    y = round(h*(.41 if overlay else .32 if mixed else .78))
    white = [p for p in range(36 if partial else 21,97 if partial else 109) if p%12 in (0,2,4,5,7,9,11)]
    left = round(w*.065) if overlay else 0
    step = (w*.875 if overlay else w)/len(white)
    pos = {}
    canvas = np.full((h,w,3),(29,21,16),dtype=np.uint8)
    floor = round(y+step*3) if mixed else h
    for p in range(white[0],white[-1]+1):
        i = sum(q<p for q in white)
        offset = {1:-.14,3:.14,6:-.20,10:.20}.get(p%12,0.) if physical else 0.
        pos[p] = left+round((i+(.5 if p in white else offset))*step)
    for i,p in enumerate(white):
        x = round(i*step)
        cv2.rectangle(canvas,(x+1,y),(round((i+1)*step)-1,floor-1),(242,246,248),-1)
        cv2.line(canvas,(x,0),(x,y-1),(43,35,32),1)
    for p,x in pos.items():
        if p not in white:
            cv2.rectangle(canvas,(round(x-.27*step),y),(round(x+.27*step),round(y+(floor-y)*.64)),(12,11,15),-1)
    if score:
        canvas[:h//4] = 245
        for base in (h//22,h//7):
            for i in range(5):
                cv2.line(canvas,(10,base+6*i),(w-10,base+6*i),(20,20,20),1)
    # The shipped OpenCV deliberately omits a second FFmpeg DLL. Decode the
    # supplied camera view through the same bounded pipe as the application.
    camera=nullcontext(None)
    if mixed or overlay:
        from vision.video import frames,preview
        ph,pw=preview(clip).shape[:2]
        camera=frames(clip,(pw,ph),color=True,fps=fps)
    length = duration or (max(e['offset_s'] for e in truth)+lead+1)
    def position(t):
        if not variable:return speed*t
        return speed*(.75*t+.7*max(0,t-length*.47))
    cmd = [fixture_encoder(),'-nostdin','-v','error','-f','rawvideo','-s',f'{w}x{h}',
           '-pix_fmt','bgr24','-r',str(fps),'-i','pipe:0']
    if audio:
        other = sample.with_suffix('.mp4') if wrong else clip
        cmd += ['-i',str(other),'-map','0:v:0','-map','1:a:0','-c:a','copy']
    if vfr:
        cmd += ['-vf',"select='not(eq(mod(n,5),0))'",'-fps_mode','vfr']
    cmd += ['-c:v','libx264','-preset','veryfast','-crf','22','-pix_fmt','yuv420p','-n',str(path)]
    path.parent.mkdir(parents=True,exist_ok=True)
    with camera as cam,subprocess.Popen(cmd,stdin=subprocess.PIPE,creationflags=NO_WINDOW) as process:
        for k in range(round(length*fps)):
            t = k/fps
            image = canvas.copy()
            if decorated:
                gap=max(12,round(speed*.48))
                for grid in range(round(position(t))%gap,y,gap):
                    cv2.line(image,(0,grid),(w-1,grid),(60,56,55),1)
            if cam is not None:
                part=next(cam,None)
                if part is None and k==0:raise RuntimeError('Empty camera fixture')
                if part is not None:
                    if overlay:
                        image[y:] = cv2.resize(part,(w,h))[y:]
                    else:
                        image[floor:] = cv2.resize(part[345:],(w,h-floor))
            for e in truth:
                p = e['midi']
                if p not in pos:
                    continue
                a,b = e['onset_s']+lead,e['offset_s']+lead
                bottom,top = round(y+position(t)-position(a)),round(y+position(t)-position(b))
                if bottom<0 or top>=y:
                    continue
                x,r = pos[p],round(step*(.37 if p in white else .23))
                color = (186,192,194) if mono else (246,155,32) if p<60 else (60,217,103)
                top = max(h//4 if score else 0,top)
                if decorated and min(bottom,y-1)>=top:
                    # A second renderer with a bevel, labels inside rounded
                    # notes, coloured pressed keys, and a moving horizontal grid.
                    edge = min(bottom,y-1)
                    radius = max(1,round(r*.55))
                    thick = max(1,r*2)
                    shade = tuple(int(c*.65) for c in color)
                    region = image[:y]
                    cv2.line(region,(x,top+radius),(x,edge-radius),shade,thick,cv2.LINE_AA)
                    cv2.line(region,(x,top+radius),(x,edge-radius),color,max(1,thick-3),cv2.LINE_AA)
                    if edge-top>2*r and p in white:
                        letter='CCDDEFFGGAAB'[p%12]
                        cv2.putText(region,letter,(x-r+1,edge-3),cv2.FONT_HERSHEY_SIMPLEX,
                                    r*.06,(32,24,12),1,cv2.LINE_AA)
                    if a<=t<b:
                        k0,k1=(y+round((floor-y)*.66),floor) if p in white else (y,y+round((floor-y)*.61))
                        cv2.rectangle(image,(x-r,k0),(x+r,k1),color,-1)
                elif min(bottom,y-1)>=top:
                    cv2.rectangle(image,(x-r,top),(x+r,min(bottom,y-1)),color,-1)
                if glow and abs(a-t)<.07:
                    cv2.circle(image,(x,y),round(step*.6),(239,235,232),-1)
            if t<begin:
                image[:]=0
            if mirror:
                image = cv2.flip(image,1)
            process.stdin.write(image)
        process.stdin.close()
        if process.wait():
            raise RuntimeError('生成测试视频失败。')
    return [dict(e,onset_s=e['onset_s']+lead,offset_s=e['offset_s']+lead)
            for e in truth if e['midi'] in pos and begin<=e['onset_s']+lead<length]


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('path',type=Path)
    for key,value in [('width',960),('fps',30),('speed',150),('lead',.8),('duration',None)]:
        parser.add_argument('--'+key,type=type(value) if value is not None else float,default=value)
    for flag in ('mixed','audio','partial','mirror','score','mono','glow','vfr','physical','wrong','overlay','variable','decorated'):
        parser.add_argument('--'+flag,action='store_true')
    print(len(draw(**vars(parser.parse_args()))),'existing events')
