"""End-to-end isolated replay, import reuse and forced decoder fallback checks."""
import argparse
import json
import os
from pathlib import Path
import shutil
from statistics import median
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
REPEATS=5


def run(opts,tmp):
    app=opts.app.resolve()
    sys.path.insert(0,str(app/'app'))
    os.environ.update(PIANOSCORE_DATA=str(tmp),SHIPU_JOB_TEMP=str(tmp/'scratch'))
    (tmp/'scratch').mkdir()
    os.chdir(app)
    from engine import fingerprint
    from pipeline import process
    from fingering.review import read_json
    from sources import stream_hash
    from test_feedback import verify
    files=ROOT/'tests'
    records={}
    output=tmp/'output'

    def emit(value):
        if any(s in value for s in ('完成 ·','复用已核对','回退','已跳过','回放自校','无法','失败')):
            print(value,flush=True)

    def transcribe(src,**kw):
        return process(src,base=output,device=opts.device,cloud=False,emit=emit,**kw)

    def result_hashes(job):
        # Compare core transcription artifacts across two installed versions.
        # Exclude wall-clock diagnostics, absolute job paths and ZIP timestamps.
        required=('performance.mid','score.mid','score.musicxml')
        extras=('analysis/duet.musicxml','analysis/notes.json','analysis/duet.mid',
                'feedback/score.mid','fingering_draft.musicxml')
        return {name:fingerprint(job/name) for name in required+extras
                if name in required or (job/name).is_file()}

    def same(source,job):
        original=fingerprint(job/'run.json')
        samples=[]
        with patch('pipeline.setup',side_effect=AssertionError('Unexpected model load')):
            for _ in range(REPEATS):
                # The Windows monotonic clock can quantize short MIDI runs to zero.
                t=time.perf_counter_ns()
                other=transcribe(source)
                samples.append(round((time.perf_counter_ns()-t)*1e-9,6))
                assert other==job and fingerprint(job/'run.json')==original
                assert not list((tmp/'scratch').iterdir())
        return dict(reuse_s=median(samples),reuse_samples_s=samples,output_hashes=result_hashes(job))

    if 'audio' in opts.modes:
        sound=files/'春日小练习.wav'
        digest=fingerprint(sound)
        folder=transcribe(sound)
        meta=read_json(folder/'run.json')
        assert meta['status']=='complete' and meta['comparison']['comparison']=='ready'
        assert meta['feedback']['status']=='improved'
        verify(files/'春日小练习.mid',folder/'feedback/score.mid')
        records['audio']=dict(first_s=meta['elapsed_s'],**same(sound,folder),
                              changes=meta['feedback']['changes'],phases=meta['timings'])
        assert fingerprint(sound)==digest

    if 'midi' in opts.modes:
        score=files/'春日小练习.mid'
        digest=fingerprint(score)
        folder=transcribe(score)
        meta=read_json(folder/'run.json')
        assert 'feedback' not in meta and not (folder/'audio').exists()
        assert fingerprint(score)==fingerprint(folder/'performance.mid')==digest
        records['midi']=dict(first_s=meta['elapsed_s'],**same(score,folder),
                             decoder=meta['duet'].get('decoder'))
        if meta['device']=='cuda':
            with patch('music.decoder._validate',return_value=False):
                retried=transcribe(score,reuse=False)
            data=read_json(retried/'run.json')
            assert retried!=folder and data['duet']['decoder']['mismatches']>0
            for name in ('score.musicxml','score.mid','analysis/notes.json','analysis/duet.musicxml'):
                assert fingerprint(retried/name)==fingerprint(folder/name),name
            print('PASS native fallback and full re-analysis produced identical notation')
            records['midi']['fallback']=data['duet']['decoder']

    if 'video' in opts.modes:
        sample=files/'vision/samples/2024-04-08_22-49-18.mp4'
        original=fingerprint(sample)
        link='https://www.bilibili.com/video/BV1Test00003/?p=1'
        copies=[]
        def fetch(url,notify,root):
            assert url==link
            clip=root/'local-clip.mp4'
            shutil.copyfile(sample,clip)
            copies.append(clip)
            return clip,dict(method='download',site='B站',title='Local QA',id='BV1Test00003-P1',
                             url=link,sha256=original)
        with patch('pipeline.download',fetch):
            folder=transcribe(link)
            data=read_json(folder/'run.json')
            assert data.get('video_removed') and data['vision']['status']=='ready'
            assert data['origin']['stream_sha256']==stream_hash(sample)
            records['video']=dict(first_s=data['elapsed_s'],**same(link,folder),
                                  candidates=data['vision']['candidates'])
        assert len(copies)==REPEATS+1 and all(not p.exists() for p in copies)
        assert fingerprint(sample)==original
        print('PASS',len(copies),'isolated downloads, reused after content checks, no retained videos')
    assert not list((tmp/'scratch').iterdir())
    return records


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--device',choices=['cuda','cpu','auto'],default='auto')
    parser.add_argument('--modes',nargs='+',choices=['midi','audio','video'],default=['audio','midi','video'])
    parser.add_argument('--out',type=Path)
    parser.add_argument('--compare',type=Path,help='Prior JSON output from the same local fixtures and device')
    options=parser.parse_args()
    if options.out:options.out=options.out.resolve()
    reference=json.loads(options.compare.read_text(encoding='utf8')) if options.compare else None
    sys.path.insert(1,str(ROOT/'tests'))
    with TemporaryDirectory(dir=ROOT/'.build') as td:
        results=run(options,Path(td))
    if options.out:
        options.out.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf8')
    if reference is not None:
        for mode,data in results.items():
            expected=reference[mode]['output_hashes']
            actual=data['output_hashes']
            delta=[key for key in expected.keys()|actual.keys() if expected.get(key)!=actual.get(key)]
            if delta:raise AssertionError((mode,'transcription changed',sorted(delta)))
            print('PASS',mode,len(actual),'matching SHA-256 results')
    print(json.dumps(results,ensure_ascii=False))
