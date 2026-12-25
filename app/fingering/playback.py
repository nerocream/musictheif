"""Local synchronized visual and audio snippets for human review."""
from pathlib import Path
import subprocess
from engine import executable, NO_WINDOW


class Clips:
    def __init__(self,report):
        from vision.video import Rectifier,camera_at
        self.source=Path(report['video'])
        self.size=report['video_size']
        self.stamp=report['video_mtime_ns']
        self.cal=report['calibration']
        self.current=camera_at(self.cal,0)
        self.rect=Rectifier(self.current)
        self.binary=executable('ffmpeg')

    def check(self):
        if not self.source.is_file():
            raise ValueError('找不到原视频。请把文件放回原路径。')
        st=self.source.stat()
        if st.st_size!=self.size or st.st_mtime_ns!=self.stamp:
            raise ValueError('原视频已改变，请确认版本并重新分析。')

    def strip(self,t,pitch):
        import cv2
        import numpy as np
        from vision.video import Rectifier,frames,FPS,camera_at
        from vision.keyboard import marked,key_x
        self.check()
        # Decode a short PTS-resampled interval, never load the entire movie.
        t=max(0,t)
        camera=camera_at(self.cal,t)
        if camera is not self.current:
            self.rect=Rectifier(camera)
            self.current=camera
        if self.rect.limits and not self.rect.limits[0]<=pitch<=self.rect.limits[1]:
            raise ValueError('这个音位于画面之外，保留演奏 MIDI。')
        start=max(0,t-3/FPS)
        mid=round((t-start)*FPS)
        with frames(self.source,self.rect.size,start=start,limit=mid+4,
                    binary=self.binary,color=True) as seq:
            shots=[self.rect(img) for img in seq]
        if not shots:
            raise ValueError('此位置没有画面。')
        middle=min(mid,len(shots)-1)
        main=marked(shots[middle],pitch,self.rect.limits)
        x=min(640,max(0,round(key_x(pitch))-80))
        detail=[]
        for i in (max(middle-3,0),middle,min(middle+3,len(shots)-1)):
            clip=shots[i][:,x:x+160].copy()
            cx=round(key_x(pitch))-x
            cv2.arrowedLine(clip,(cx,8),(cx,18),(0,180,255),2,tipLength=.5)
            cv2.putText(clip,f'{start+i/FPS:.2f} s',(4,139),cv2.FONT_HERSHEY_SIMPLEX,.41,
                        (0,0,0),3,cv2.LINE_AA)
            cv2.putText(clip,f'{start+i/FPS:.2f} s',(4,139),cv2.FONT_HERSHEY_SIMPLEX,.41,
                        (255,255,255),1,cv2.LINE_AA)
            detail.append(cv2.resize(clip,(264,220)))
        gap=np.full((220,4,3),240,np.uint8)
        return np.vstack([main,np.full((5,800,3),240,np.uint8),
                          np.hstack([detail[0],gap,detail[1],gap,detail[2]])])[:,:,::-1]

    def sound(self,t,audio=None):
        self.check()
        play_audio(audio or self.source,t,self.binary)


def play_audio(source,t,binary=None):
    import winsound
    args=[binary or executable('ffmpeg'),'-nostdin','-v','error','-protocol_whitelist','file',
          '-ss',f'{max(t-1.6,0):.4f}','-i',source,'-t','3.6','-map','0:a:0','-vn',
          '-ac','1','-ar','44100','-c:a','pcm_s16le','-f','wav','pipe:1']
    p=subprocess.run(args,capture_output=True,timeout=18,creationflags=NO_WINDOW)
    if p.returncode or len(p.stdout)<100:
        raise ValueError('没有可用的原声音轨。')
    winsound.PlaySound(p.stdout,winsound.SND_MEMORY|winsound.SND_NODEFAULT)
