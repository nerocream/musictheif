"""Compare bundled FFmpeg and the previous build with synthetic, local inputs.

Only the development binary produces fixtures. Every output used for recognition,
decoding, remuxing, frame timestamps or cache identity is tested with the release
binary. No source files or network access are needed.
"""
import argparse
import ast
from pathlib import Path
import hashlib
import json
import re
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
REFERENCE=ROOT/'tools/ffmpeg.exe'
AUDIO={
    'wav':'pcm_s24le','aif':'pcm_s16be','aiff':'pcm_s24be','mp3':'libmp3lame',
    'aac':'aac','m4a':'aac','flac':'flac','wma':'wmav2','ogg':'libvorbis','opus':'libopus',
    'lossless.m4a':'alac',
}
VIDEO={
    'mp4':('libx264','aac'), 'm4v':('libx264','aac'), 'mov':('libx265','aac'),
    'webm':('libvpx-vp9','libopus'), 'av1.webm':('libaom-av1','libopus'),
    'mkv':('libx264','flac'), 'avi':('mpeg4','libmp3lame'), 'flv':('libx264','aac'),
    'ts':('libx264','aac'), 'm4s':('libx264','aac'), 'vfr.mp4':('libx264','aac'),
}


def formats():
    nodes=ast.parse((ROOT/'app/pipeline.py').read_text(encoding='utf8')).body
    return {node.value for stmt in nodes if isinstance(stmt,ast.Assign) and
            any(getattr(t,'id','') in ('VIDEO','MEDIA') for t in stmt.targets)
            for node in stmt.value.elts if isinstance(node,ast.Constant)}


def ff(binary,args,*,info=False):
    cmd=[binary,'-hide_banner','-nostdin','-v','info' if info else 'error','-threads','2',*args]
    proc=subprocess.run(cmd,timeout=60,capture_output=True,
                        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if proc.returncode:raise RuntimeError(proc.stderr.decode('utf8','replace')[-680:])
    if info:
        timestamps=re.findall(rb'\bn:\s*\d+\s+pts:\s*(-?\d+)\s+pts_time:',proc.stderr)
        if not timestamps:raise ValueError('No frame timestamp')
        return b' '.join(timestamps)+b'\n'+proc.stdout
    return proc.stdout


def fixture(path,video,key):
    args=[]
    if video:args+=['-f','lavfi','-i','testsrc2=size=224x128:rate=25:duration=0.96']
    args+=['-f','lavfi','-i','anoisesrc=color=pink:seed=47:sample_rate=48000:duration=0.96','-ac','2']
    if video:
        v,a=VIDEO[key]
        args+=['-c:v',v,'-threads:v','2','-pix_fmt','yuv420p']
        if v=='libx265':args+=['-x265-params','pools=1:log-level=error']
        if v=='libaom-av1':args+=['-cpu-used','8','-usage','realtime']
        if key=='vfr.mp4':args+=['-vf',"select='not(eq(mod(n,4),0))'",'-fps_mode','vfr']
        if key=='m4s':args+=['-movflags','+frag_keyframe+empty_moov','-f','mp4']
    else:a=AUDIO[key]
    ff(REFERENCE,[*args,'-c:a',a,'-n',path])


def check_transport_streams(candidate,folder):
    """Compare the UI, scene and hand readers to an uninterrupted decode."""
    sys.path.insert(0,str(ROOT/'app'))
    from vision.video import frames,preview,timed_frames

    long=folder/'长关键帧间隔.TS'
    ff(REFERENCE,['-f','lavfi','-i','testsrc2=size=224x128:rate=25:duration=20',
                  '-f','lavfi','-i','anoisesrc=color=pink:seed=43:sample_rate=44100:duration=20',
                  '-c:v','libx264','-g','200','-sc_threshold','0','-threads:v','2',
                  '-c:a','aac','-f','mpegts','-n',long])
    size=(224,128)
    count=0
    for source,points in ((folder/'测试 01.ts',(.13,.5,.86)),
                          (long,(1.,6.21,8.,9.6,14.01,17.25,19.85))):
        with timed_frames(source,size,binary=candidate) as seq:
            reference=[(t,hashlib.sha256(image).digest()) for t,image in seq]
        for at in points:
            expected=next(pair for pair in reference if pair[0]>=at-1e-6)
            with timed_frames(source,size,binary=candidate,start=at,limit=1) as seq:
                time,image=next(seq)
            with frames(source,size,binary=candidate,start=at,color=True,limit=1) as seq:
                hand=next(seq)
            assert abs(time-expected[0])<1e-5,(source.name,at,time,expected[0])
            for view in (image,hand,preview(source,at,candidate)):
                assert hashlib.sha256(view).digest()==expected[1],(source.name,at)
            count+=1
    print('PASS MPEG-TS lookups',count,'positions, including the last GOP and long key gaps')


def check(candidate,folder):
    expected=json.loads((ROOT/'config/components.json').read_text(encoding='utf8'))['ffmpeg']
    with REFERENCE.open('rb') as src:
        if hashlib.file_digest(src,'sha256').hexdigest()!=expected['sha256']:
            raise ValueError('Unexpected development binary')
    declared=formats()
    if declared!={'.'+key.split('.')[-1] for key in (*AUDIO,*VIDEO)}:
        raise AssertionError('Check every supported audio and video suffix')
    total=0
    failures=[]
    def compare(op,args,*,info=False):
        nonlocal total
        reference=ff(REFERENCE,args,info=info)
        result=ff(candidate,args,info=info)
        # PNG's DEFLATE stream can differ across zlib implementations. The
        # application consumes the decoded pixels, including their shape.
        if op=='preview':
            import cv2
            import numpy as np
            def pixels(data):
                img=cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_COLOR)
                if img is None or img.shape!=(128,224,3):raise ValueError('Invalid PNG preview')
                return img.tobytes()
            reference,result=pixels(reference),pixels(result)
        if not reference or result!=reference:
            failures.append((key,op,len(reference),len(result)))
        total+=1
    for key in (*AUDIO,*VIDEO):
        video=key in VIDEO
        src=folder/('测试 01.'+key)
        fixture(src,video,key)
        main=['-protocol_whitelist','file','-i',src]
        mapping=['-map','0:V:0','-map','0:a:0?'] if video else ['-map','0:a:0']
        ff(candidate,['-xerror',*main,*mapping,'-t','0.5','-f','null','-'])
        for ac,rate,fmt in [('2','44100','s16le'),('1','16000','f32le')]:
            compare(fmt,[*main,'-map','0:a:0','-vn','-ac',ac,'-ar',rate,'-f',fmt,'pipe:1'])
        compare('framehash',['-copyts',*main,*mapping,'-c','copy','-f','framehash','-hash','sha256','pipe:1'])
        if not video:continue
        compare('hash',[*main,'-map','0:V:0','-c','copy','-f','hash','-hash','sha256','pipe:1'])
        frames=[*main,'-map','0:V:0','-an','-sn','-dn','-filter_threads','1']
        compare('preview',[*frames,'-frames:v','1','-c:v','png','-f','image2pipe','pipe:1'])
        for pix in ('gray','rgb24','bgr24'):
            filters='setpts=PTS-STARTPTS,fps=25:start_time=0:round=near,trim=start_frame=1,setpts=PTS-STARTPTS,scale=200:110'
            if pix=='rgb24':filters+=',format=rgb24,crop=200:50:0:17'
            if pix=='bgr24':
                filters=("select='isnan(prev_selected_t)+gte(t-prev_selected_t,0.13)',"
                         'scale=200:110:flags=bilinear,crop=200:74:0:11:exact=1,settb=expr=1/1000000,showinfo=checksum=0')
            compare(pix,[*frames,'-vf',filters,'-fps_mode','passthrough','-pix_fmt',pix,'-threads','1',
                         '-c:v','rawvideo','-f','rawvideo','pipe:1'],info=pix=='bgr24')
        remux=folder/(key+'-copy.mkv')
        ff(candidate,[*main,*mapping,'-c','copy','-n',remux])
        # Remuxing some formats changes the packet representation. Decode both
        # builds from the exact same MKV to exercise both stored tracks.
        compare('remux',['-i',remux,'-map','0:a:0','-vn','-ac','2','-ar','44100','-f','s16le','pipe:1'])
        ff(candidate,['-xerror','-i',remux,*mapping,'-t','0.5','-f','null','-'])
    # Audio and video often arrive as separate fragmented streams. Verify
    # the local merge path without contacting a service or invoking yt-dlp.
    for key in ('m4s','av1.webm'):
        src=folder/('测试 01.'+key)
        streams=[]
        for kind in ('v','a'):
            path=folder/(kind+'-fragment.'+key)
            out_args=['-movflags','+frag_keyframe+empty_moov','-f','mp4'] if key=='m4s' else []
            ff(REFERENCE,['-i',src,'-map','0:'+kind+':0','-c','copy',*out_args,'-n',path])
            streams.append(path)
        merged=folder/('merged-'+key+'.mkv')
        ff(candidate,['-i',streams[0],'-i',streams[1],'-map','0:v:0','-map','1:a:0',
                      '-c','copy','-n',merged])
        for kind,pix in (('v',['-an','-fps_mode','passthrough','-pix_fmt','bgr24','-threads','1','-f','rawvideo']),
                         ('a',['-vn','-ac','2','-ar','44100','-f','s16le'])):
            args=['-map','0:'+kind+':0',*pix,'pipe:1']
            expected=ff(REFERENCE,['-i',src,*args])
            actual=ff(candidate,['-i',merged,*args])
            # Container start-time adjustment may add or drop initial codec
            # padding. Use packet hashing to check that remuxing copies data.
            if not expected or not actual:raise AssertionError((key,kind,'empty merge'))
            if kind=='v' and expected!=actual:raise AssertionError((key,kind,'remux frames'))
            compare('merged-'+kind,['-i',merged,*args])
            def identity(tool,path):
                return ff(tool,['-i',path,'-map','0:'+kind+':0','-c','copy',
                                '-f','hash','-hash','sha256','pipe:1'])
            if identity(REFERENCE,streams[int(kind=='a')])!=identity(candidate,merged):
                raise AssertionError((key,kind,'remux changed packets'))
    if failures:raise AssertionError(failures)
    check_transport_streams(candidate,folder)
    print('PASS',len(declared),'suffixes,',len(AUDIO)+len(VIDEO),'fixtures,',total,
          'byte comparisons,',len(VIDEO),'remuxes, 2 split-track merges and strict probe decoding')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--candidate',type=Path,default=ROOT/'packaging/ffmpeg/ffmpeg.exe')
    opt=parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='media-',dir=ROOT/'.build') as temp:
        check(opt.candidate.resolve(),Path(temp))
