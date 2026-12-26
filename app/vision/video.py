"""Read display-rotated local video using FFmpeg PTS, never the nominal frame count."""
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile
import re
from queue import Queue
from threading import Thread

import cv2
import numpy as np

from engine import executable, NO_WINDOW

FPS = 25
SIZE = (800, 144)


def media_info(src, binary=None):
    """Read the container header without relying on a separately installed ffprobe."""
    cmd = _input(src,0,binary,1,'info')
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                          timeout=35, creationflags=NO_WINDOW)
    log = proc.stderr.decode('utf8','replace')
    duration = re.search(r'^\s*Duration: (\d+):(\d+):([\d.]+)',log,re.M)
    seconds = None
    if duration:
        hours,minutes,s = map(float,duration.groups())
        seconds = 3600*hours+60*minutes+s
    streams = re.findall(r'^\s*Stream #\d+:\d+.*',log,re.M)
    audio = any('Audio:' in line for line in streams)
    video = any('Video:' in line and 'attached pic' not in line for line in streams)
    return dict(duration_s=seconds,has_audio=audio if streams else None,has_video=video)


@contextmanager
def timed_frames(src, size, *, binary=None, band=None, start=0., duration=None, limit=None,
                 min_interval=0.):
    """Native-rate (presentation seconds, BGR) pairs with bounded picture memory.

    Both seeks and full passes use the container's presentation timeline, including
    any offset of the first video frame relative to the first audio packet.
    """
    w,h = map(int,size)
    a,b = map(int,band or (0,h))
    if not 0<=a<b<=h or not 0<w<=8192 or h>8192:
        raise ValueError('视频读取区域越界。')
    args,filters = _window(src,start,binary,threads=2,log='info')
    if min_interval>0:
        # Drop redundant pictures before scaling. Keep original PTS, including
        # variable frame rate and the offset of the first video packet.
        filters.append(f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{min_interval:.6f})'")
    filters.append(f'scale={w}:{h}:flags=bilinear')
    if band:
        filters.append(f'crop={w}:{b-a}:0:{a}:exact=1')
    # Get the timestamp from the very same filter graph that emits the pixels.
    # A background reader prevents the FFmpeg diagnostics pipe from filling.
    filters += ['settb=expr=1/1000000','showinfo=checksum=0']
    args += ['-nostats','-filter_threads','1','-vf',','.join(filters)]
    if duration is not None:
        args += ['-t',f'{duration:.6f}']
    if limit is not None:
        args += ['-frames:v',str(int(limit))]
    args += ['-fps_mode','passthrough','-pix_fmt','bgr24','-threads','1',
             '-c:v','rawvideo','-f','rawvideo','pipe:1']
    pattern = re.compile(rb'Parsed_showinfo[^]]*\]\s+n:\s*(\d+)\s+pts:\s*(-?\d+)',re.I)
    times = Queue()
    with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          creationflags=NO_WINDOW) as proc:
        def drain():
            try:
                for line in proc.stderr:
                    if b'pts_time:' not in line:
                        continue
                    match = pattern.search(line)
                    if match:
                        times.put((int(match[1]),int(match[2])/1_000_000))
            finally:
                times.put(None)
        reader = Thread(target=drain,name='video-pts',daemon=True)
        reader.start()
        def read():
            length = w*(b-a)*3
            index,previous = 0,-1.
            while raw:=proc.stdout.read(length):
                pair = times.get(timeout=12)
                if len(raw)!=length or pair is None or pair[0]!=index:
                    raise IOError('视频帧与时间戳不一致。')
                index += 1
                t = start+pair[1]
                if t<previous:
                    raise IOError('视频时间戳不连续。')
                if t>previous:
                    yield t,np.frombuffer(raw,np.uint8).reshape(b-a,w,3)
                previous = t
            if proc.wait(timeout=30):
                raise IOError('无法读取视频画面。')
        try:
            yield read()
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.stdout.close()
            reader.join(timeout=5)


def _input(src,seconds,binary,threads,log):
    args = [binary or executable('ffmpeg'), '-nostdin', '-hide_banner', '-v', log,
            '-protocol_whitelist', 'file', '-threads', str(threads)]
    if seconds:
        args.extend(['-ss', f'{max(0,seconds):.6f}'])
    return args + ['-i', str(Path(src).resolve())]


def _args(src, seconds=0, binary=None, *, threads=3, log='error'):
    return _input(src,seconds,binary,threads,log)+['-map','0:V:0','-an','-sn','-dn']


def _ts_seek(src,start,binary):
    """Find a decodable key frame before the request in an unindexed transport stream."""
    # Seeking straight to a P/B frame often skips the rest of its GOP. Probe
    # only key frames, backing up further on long GOPs or a sparse final segment.
    for lead in (4.,12.,36.,108.):
        if start<=lead:break
        seek=start-lead
        args=_args(src,seek,binary,threads=1,log='info')
        args[1:1]=['-copyts','-start_at_zero','-skip_frame','nokey']
        try:
            probe=subprocess.run(args+['-nostats','-vf','showinfo=checksum=0','-frames:v','1','-f','null','-'],
                                 stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=8,creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            break
        hit=re.search(rb'Parsed_showinfo[^\]]*\].*?pts_time:\s*([0-9]+(?:\.[0-9]+)?)',probe.stderr)
        if not probe.returncode and hit and float(hit[1])<=start:
            return seek
    return 0.


def _window(src,start,binary,*,threads=3,log='error'):
    if not start or Path(src).suffix.lower()!='.ts':
        return _args(src,start,binary,threads=threads,log=log),[]
    # Keep the same presentation clock as a sequential decode. Trim before
    # scaling or frame sampling, then restore the offset expected by showinfo.
    if not np.isfinite(start):raise ValueError('视频时间无效。')
    start=max(0.,float(start))
    args=_args(src,_ts_seek(src,start,binary),binary,threads=threads,log=log)
    args[1:1]=['-copyts','-start_at_zero']
    return args,[f'trim=start={start:.6f}','settb=expr=1/1000000',f'setpts=PTS-{round(start*1_000_000)}']


def preview(src, seconds=0, binary=None):
    args,filters=_window(src,seconds,binary)
    if filters:args+=['-vf',','.join(filters)]
    p = subprocess.run(args +
                       ['-frames:v','1','-c:v','png','-f','image2pipe','pipe:1'],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=40,
                       creationflags=NO_WINDOW)
    if not p.returncode and p.stdout:
        frame = cv2.imdecode(np.frombuffer(p.stdout,np.uint8), cv2.IMREAD_COLOR)
        if frame is not None:
            return frame
    raise ValueError('无法提取这一时刻的画面，请检查视频或换个时间。')


@contextmanager
def frames(src, size, *, start=0, limit=None, binary=None, color=False, fps=FPS,
           rgb_band=None, first_frame=0):
    """A bounded pipe. Rebase to the first video frame and resample by presentation time.

    The residual offset relative to the separately extracted audio is estimated
    from the two independent sets of onsets, including stream-start differences.
    """
    w,h=map(int,size)
    # Up to three landmark readers and a keyboard reader can coexist. Each
    # decoder thread holds additional reference frames, even during pipe stalls.
    filter_threads=1 if w*h<=1920*1080 else 2
    # The last hand reader must decode the longest prefix to keep VFR cuts exact.
    last_part=rgb_band is not None and first_frame>0 and limit is None
    threads=2 if last_part else filter_threads
    pixel_format = 'bgr24' if color else 'gray'
    filters = f'setpts=PTS-STARTPTS,fps={fps}:start_time=0:round=near'
    if first_frame:
        # Frame-accurate partition on the resampled timeline, even with VFR or
        # a non-zero stream start. Do not rebase each piece with a separate seek.
        filters += f',trim=start_frame={int(first_frame)},setpts=PTS-STARTPTS'
    filters += f',scale={w}:{h}'
    if rgb_band is not None:
        top, bottom = map(int, rgb_band)
        if not 0 <= top < bottom <= h:
            raise ValueError('手部画面裁切越界。')
        h = bottom-top
        color, pixel_format = True, 'rgb24'
        # Crop after colour conversion to keep the same chroma samples at odd rows.
        filters += f',format=rgb24,crop={w}:{h}:0:{top}'
    cmd,prefix = _window(src,start,binary,threads=threads)
    cmd += ['-filter_threads',str(filter_threads),'-vf',','.join([*prefix,filters])]
    if limit is not None:
        cmd += ['-frames:v',str(int(limit))]
    cmd += ['-pix_fmt',pixel_format,'-c:v','rawvideo','-threads','1','-f','rawvideo','pipe:1']
    shape=(h,w,3) if color else (h,w)
    nbytes=w*h*(3 if color else 1)
    with tempfile.TemporaryFile() as log, subprocess.Popen(
            cmd,stdout=subprocess.PIPE,stderr=log,creationflags=NO_WINDOW) as p:
        def read():
            while True:
                buf = p.stdout.read(nbytes)
                if not buf:
                    break
                if len(buf)!=nbytes:
                    raise IOError('视频解码中途结束。')
                yield np.frombuffer(buf,np.uint8).reshape(shape)
            if p.wait(timeout=30):
                log.seek(0)
                raise IOError('帧解码失败。'+log.read().decode('utf8','replace')[-420:])
        try:
            yield read()
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()


def in_hand_range(ranges,t):
    """No range restriction for legacy runs, manual retries and continuous action."""
    return not ranges or any(a<=t<b for a,b in ranges)


def camera_at(cal,t):
    for segment in reversed(cal.get('segments',())):
        if t>=segment['start_s']:
            return segment
    return cal


class Rectifier:
    """PianoVid-R reference geometry. Precompute remap once per fixed camera."""
    def __init__(self, calibration):
        self.size = (calibration['width'],calibration['height'])
        self.identity = calibration.get('method') == 'rectified'
        self.bounds = calibration.get('crop')
        self.mask = calibration.get('mask_px')
        self.limits = calibration.get('visible_midi')
        if self.identity:
            return
        src = np.float32(calibration['corners'])
        dst = np.float32([[0,0],[3599,0],[3599,441],[0,441]])
        mat=cv2.getPerspectiveTransform(dst,src)
        # Coordinates in the raw display frame for the 3600 x 648 intermediate.
        # Fixed-point conversion avoids rebuilding a sampling grid for every frame.
        y,x=np.ogrid[:648,:3600]
        scale = mat[2,0]*x + mat[2,1]*y + mat[2,2]
        def axis(i):
            return ((mat[i,0]*x + mat[i,1]*y + mat[i,2])/scale).astype(np.float32)
        sx,sy=axis(0),axis(1)
        if self.bounds:
            x1,y1,x2,y2=self.bounds
            outside=(sx<x1)|(sx>=x2)|(sy<y1)|(sy>=y2)
            sx[outside]=-5
        self.maps = cv2.convertMaps(sx,sy,cv2.CV_16SC2)

    def __call__(self, frame):
        if frame.shape[1::-1] != self.size:
            raise ValueError('画面分辨率与校准不一致。')
        if self.identity:
            return frame
        border=cv2.BORDER_CONSTANT if self.bounds else cv2.BORDER_REPLICATE
        big=cv2.remap(frame,*self.maps,cv2.INTER_CUBIC,borderMode=border)
        out=cv2.resize(big,SIZE,interpolation=cv2.INTER_AREA)
        if self.mask:
            out[:,:self.mask[0]]=0
            out[:,self.mask[1]:]=0
        return out
