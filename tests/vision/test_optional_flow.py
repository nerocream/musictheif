"""End-to-end import and later optical analysis. No cloud, account or downloads."""
import argparse
from pathlib import Path
import os
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]


def check(args,tmp):
    app=args.app.resolve()
    sample=sorted((ROOT/'tests/vision/samples').glob('*.mp4'))[0]
    os.environ.update(PIANOSCORE_DATA=str(tmp),SHIPU_JOB_TEMP=str(tmp),QT_QPA_PLATFORM='offscreen')
    sys.path.insert(0,str(app/'app'))
    os.chdir(app)
    from engine import fingerprint
    from pipeline import process,retry_vision
    from fingering.review import read_json
    from reuse import _success
    url='https://www.bilibili.com/video/BV1Test00003/?p=1'
    downloaded=[]
    def fetch(value,log,root,*,audio_only=False):
        assert value==url
        clip=root/'clip.mkv'
        if audio_only:
            from engine import executable,NO_WINDOW
            import subprocess
            subprocess.run([executable('ffmpeg'),'-v','error','-nostdin','-i',sample,'-map','0:a:0',
                            '-c','copy',clip],creationflags=NO_WINDOW,check=True)
        else:
            shutil.copyfile(sample,clip)
        downloaded.append((audio_only,clip))
        return clip,dict(method='download',site='B站',id='BV1Test00003-P1',url=url,
                         title='练习曲',sha256=fingerprint(clip))

    def verify(folder):
        data=read_json(folder/'run.json')
        assert data['status']=='complete' and data['score']['bars']
        for name in ('score.musicxml','score.pdf','score.mid','score.mscz','performance.mid'):
            assert (folder/name).stat().st_size
        assert not any(p.suffix in ('.wav','.mp4','.mkv') for p in folder.rglob('*'))
        assert not any(path.exists() or path.parent.exists() for _,path in downloaded)
        if args.link:
            assert data['video_removed'] and data['origin']['temporary']
        return data

    def require_supplement(plain,old,**kwargs):
        with patch('pipeline.transcribe_media',side_effect=AssertionError),patch('pipeline.compose',side_effect=AssertionError):
            result=retry_vision(plain,**options,**kwargs)
        assert result!=plain
        assert old==state(plain)
        data=verify(result)
        assert data['fingering'] and data['based_on']==str(plain)
        for f in ('performance.mid','score.mid','score.musicxml','score.pdf','analysis/layout.json'):
            assert old[f]==fingerprint(result/f)
        assert data['vision']['status']=='ready',data['vision'].get('reason')
        assert (result/'fingering_draft.pdf').is_file()
        return data
    def state(d):
        return {p.relative_to(d).as_posix():fingerprint(p) for p in d.rglob('*') if p.is_file()}

    initial=fingerprint(sample)
    src=url if args.link else sample
    options=dict(base=tmp/'results',device=args.device,cloud=False,emit=lambda _:None)
    with patch('pipeline.download',fetch):
        a=process(src,vision=False,**options)
        data=verify(a)
        assert not data['fingering'] and 'vision' not in data and not (a/'vision').exists()
        assert not (a/'fingering_draft.musicxml').exists()
        assert data['comparison']['comparison']=='ready'
        assert data['feedback']['status'] in ('unchanged','improved')
        assert not any(key in sys.modules for key in ('vision.assist','vision.pianolite','vision.hands','vision.hand_runtime'))
        assert data['transcription_check']['verified']==1
        assert data['transcription_check']['accelerated']>0
        if args.link:assert data['origin']['audio_only']
        else:assert data['source_stamp']
        old=state(a)
        with patch('pipeline.setup',side_effect=AssertionError):
            assert process(src,vision=False,**options)==a
        b=require_supplement(a,old)
        assert b['vision']['mediapipe']['status']=='ready'
        print('PASS',('link' if args.link else 'local'),'audio only, cache, supplementation,',
              b['vision']['candidates'],'labels, timings',data['elapsed_s'],b['elapsed_s'])
        if args.link:
            assert [only for only,_ in downloaded]==[True,True,False]
        if args.failures:
            with patch('vision.hands.Runtime',side_effect=OSError('isolated test')):
                c=require_supplement(a,old)
                assert c['vision']['mediapipe']['status']=='fallback' and not _success(c)
                d=require_supplement(a,old,compare=False)
                assert d['vision']['mediapipe']['status']=='fast'
            print('PASS MediaPipe unavailable, fast mode, originals and edited results protected')
    assert initial==fingerprint(sample)
    assert not list(tmp.glob('shipu-video-*')) and not list(tmp.glob('feedback-*'))
    os.chdir(ROOT)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--link',action='store_true')
    parser.add_argument('--device',default='auto')
    parser.add_argument('--failures',action='store_true')
    with TemporaryDirectory(prefix='optional-',dir=ROOT/'.build') as temp:
        check(parser.parse_args(),Path(temp))
