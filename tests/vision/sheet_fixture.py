"""Local video tests use only the supplied PDF and optionally its existing recording."""
from pathlib import Path
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from fixture_encoder import fixture_encoder

import cv2
import numpy as np
import pypdfium2 as pdf


def make(source, target, *, audio=None, duration=4, page=0, scale=1.28, cursor=True, fps=5):
    from engine import NO_WINDOW
    doc=pdf.PdfDocument(source)
    try:
        frame=doc[page].render(scale=scale).to_numpy().copy()
    finally:doc.close()
    h,w=frame.shape[:2]
    frame=frame[:h//2*2,:w//2*2]
    h,w=frame.shape[:2]
    args=[fixture_encoder(),'-nostdin','-v','error','-f','rawvideo','-s',f'{w}x{h}',
          '-pix_fmt','bgr24','-r',str(fps),'-i','pipe:0']
    if audio:args+=['-i',str(audio),'-c:a','copy']
    args+=['-c:v','libx264','-threads','2','-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-n',str(target)]
    with subprocess.Popen(args,stdin=subprocess.PIPE,creationflags=NO_WINDOW) as p:
        for i in range(int(fps*duration)):
            image=frame.copy()
            if cursor:
                section=int(4*i/(fps*duration))
                x=round((.175+.73*((4*i/(fps*duration))%1))*w)
                y=round((.105+.22*section)*h)
                cv2.line(image,(x,y),(x,y+round(.16*h)),(250,145,48),3)
            p.stdin.write(image.tobytes())
        p.stdin.close()
        assert p.wait(timeout=40)==0


def stack_score(source,video,target):
    """Render an existing four-system PDF above its existing waterfall fixture."""
    from engine import NO_WINDOW
    from scorevideo.detect import systems,bounds
    doc=pdf.PdfDocument(source)
    try:image=doc[0].render(scale=1.61).to_numpy().copy()
    finally:doc.close()
    rows=systems(image)
    assert len(rows)==4
    lines=[]
    for r in rows:
        _,a,_,b=bounds(r,rows,image.shape[1],image.shape[0])
        line=np.full((240,960,3),255,np.uint8)
        y=(240-b+a)//2
        line[y:y+b-a,:image.shape[1]]=image[a:b]
        lines.append(line.tobytes())
    args=[fixture_encoder(),'-nostdin','-v','error','-f','rawvideo','-s','960x240',
          '-pix_fmt','bgr24','-r','1/10','-i','pipe:0','-i',str(video),
          '-filter_complex','[0:v]fps=30,tpad=stop_mode=clone:stop_duration=10,format=yuv420p[top];[top][1:v]vstack=shortest=1:inputs=2[v]',
          '-map','[v]','-map','1:a?','-c:a','copy','-c:v','libx264','-threads','2',
          '-preset','veryfast','-crf','19','-pix_fmt','yuv420p','-n',str(target)]
    subprocess.run(args,input=b''.join(lines),creationflags=NO_WINDOW,check=True,timeout=120)


if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'app'))
    dest=Path(sys.argv[2])
    dest.mkdir(parents=True,exist_ok=True)
    for name,options in [('silent',{}),('recorded',dict(duration=43,audio=Path('tests/春日小练习.wav')))]:
        out=dest/(name+'.mkv')
        if not out.exists():make(Path(sys.argv[1]),out,**options)
