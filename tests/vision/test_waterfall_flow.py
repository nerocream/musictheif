"""Offline desktop pipeline regression with supplied MIDI, audio and camera samples only.

No network requests. All generated clips and revisions live under an isolated test root.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from fixture_encoder import fixture_encoder
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def camera_clips(base, score):
    """Cover the real camera with a rendered score entirely, partly, or from 6 to 12 s."""
    import pypdfium2 as pdf
    from engine import NO_WINDOW
    sample = sorted((ROOT/'tests/vision/samples').glob('*.mp4'))[0]
    image = base/'paper.png'
    doc = pdf.PdfDocument(score)
    try:
        doc[0].render(scale=1.6).to_pil().save(image)
    finally:
        doc.close()
    for stem,partial,cut in [('sheet',False,False),('sheet_hands',True,False),('alternate',False,True)]:
        out = base/(stem+'.mkv')
        crop = '195:0:160' if partial else '540:0:90'
        visible = ":enable='between(t,6,12)'" if cut else ''
        graph = ('[0:v]scale=960:540,fps=30[cam];[1:v]scale=960:-2,crop=960:'+crop+
                 '[paper];[cam][paper]overlay=0:0'+visible+'[v]')
        subprocess.run([fixture_encoder(),'-nostdin','-v','error','-i',sample,'-i',image,
                        '-filter_complex',graph,'-map','[v]','-map','0:a:0','-c:a','copy',
                        '-c:v','libx264','-preset','veryfast','-crf','25','-n',out],
                       check=True,creationflags=NO_WINDOW)
        yield stem,out


def check(opt,base):
    os.environ.update(PIANOSCORE_DATA=str(base),SHIPU_JOB_TEMP=str(base),QT_QPA_PLATFORM='offscreen')
    sys.path[:0] = [str(opt.app.resolve()/'app'),str(ROOT/'tests/vision')]
    from engine import fingerprint
    from pipeline import process,midi_stats
    from scoreedit import Score
    from fingering.review import read_json,export_midi
    from waterfall_fixture import draw
    from reuse import find
    from sources import verify_again
    import mido

    def produced(where):
        meta=read_json(where/'run.json')
        assert meta['status']=='complete' and meta['score']['bars']
        for name in ('score.musicxml','score.pdf','score.mscz','performance.mid'):
            assert (where/name).stat().st_size>0
        assert not any(p.suffix in ('.mp4','.mkv','.wav') for p in where.rglob('*'))
        return meta

    def pedal(path):
        t,changes=0.,[]
        for m in mido.MidiFile(path):
            t+=m.time
            if m.type=='control_change' and m.control==64:
                changes.append((round(t,5),m.channel,m.value))
        return changes

    runs=base/'runs'
    options=dict(base=runs,device=opt.device,cloud=False,feedback=False,waterfall=True,emit=lambda _:None)
    glow=base/'glow.mkv'
    ref=draw(glow,fps=60,glow=True,vfr=True,physical=True,mirror=True)
    url='https://www.bilibili.com/video/BV1Test00003/?p=1'
    copies=[]
    def fetch(link,emit,root,*,audio_only=False):
        assert link==url and not audio_only
        path=root/'clip.mkv'
        shutil.copyfile(glow,path)
        copies.append(path)
        return path,dict(method='download',site='B站',id='BV1Test00003-P1',url=url,
                         title='离线测试',sha256=fingerprint(path))

    with patch('pipeline.download',fetch),patch('pipeline.transcribe_media',side_effect=AssertionError):
        folder=process(url,vision=False,**options)
        data=produced(folder)
        assert data['video_removed'] and data['origin']['temporary'] and data['visual_only']
        assert data['scene']['hands']=='off' and 'vision' not in data and data['transkun'] is None
        assert 'vision.hand_runtime' not in sys.modules
        assert data['performance']['note_ons']==len(ref) and not data['performance']['cc64_events']
        assert data['performance']['sha256']==data['waterfall']['sha256']
        verify_again(glow,data['origin'])
        assert Score(folder).bar_rows
        with patch('pipeline.setup',side_effect=AssertionError):
            assert process(url,vision=False,**options)==folder
        assert len(copies)==2 and not any(p.parent.exists() for p in copies)
        proof=folder/'waterfall/events.json'
        proof.write_text('{}',encoding='utf8')
        assert find(folder.parent,data['reuse']['input']) is None
        assert not Score(folder).bar_rows
    print('PASS silent link, optional fingers, temporary cleanup, cache, modified evidence',flush=True)

    crop=base/'cropped.mkv'
    draw(crop,partial=True,mono=True,score=True,mirror=True,width=832,fps=24)
    try:
        process(crop,vision=False,**options)
    except ValueError as exc:
        assert '校准' in str(exc)
    else:
        raise AssertionError('A silent, unanchored grid must not guess its octave')
    assert not list((runs/'cropped').glob('*/performance.mid'))
    calibration=dict(low=36,high=96,left=0.,right=1.,line=.78,mirror=True)
    manual=produced(process(crop,vision=False,bar_calibration=calibration,**options))
    assert manual['visual_only'] and manual['performance']['note_ons']==len(ref)
    print('PASS ambiguous silent clip blocked and calibrated successfully',flush=True)

    erroneous=base/'wrong.mkv'
    draw(erroneous,audio=True,wrong=True)
    wrong=process(erroneous,vision=False,**options)
    info=produced(wrong)
    assert info['waterfall']['status']=='mismatch' and not info['waterfall']['additions']
    assert not Score(wrong).bar_rows
    assert info['performance']['sha256']!=info['waterfall']['sha256']
    print('PASS unrelated sound kept separate',flush=True)

    mixed=base/'mixed.mkv'
    draw(mixed,fps=60,mixed=True,lead=0.,audio=True)
    original=fingerprint(mixed)
    folder=process(mixed,vision=True,**options)
    data=produced(folder)
    assert data['scene']['hands']=='detected' and data['vision']['candidates']>0
    assert data['waterfall']['status']=='aligned'
    assert data['waterfall']['matched']>=.9*data['performance']['note_ons']
    assert not data.get('visual_only') and data['performance']['cc64_events']
    model=Score(folder)
    additions=[r for r in model.report['differences'] if 'bar_x' in r]
    assert additions and all(r['manual_only'] for r in additions)
    assert not model.state['changes']
    for event in additions:
        model.toggle_difference(event)
    assisted=export_midi(folder)
    assert midi_stats(assisted)['note_ons']==data['performance']['note_ons']+len(additions)
    assert pedal(folder/'performance.mid')==pedal(assisted)
    assert fingerprint(folder/'performance.mid')==data['performance']['sha256']
    assert fingerprint(mixed)==original
    print('PASS independent hands and bars, manual additions, original hashes and CC64',flush=True)
    if opt.short:
        return
    for name,clip in camera_clips(base,folder/'score.pdf'):
        out=process(clip,vision=True,**options)
        meta=produced(out)
        assert meta['waterfall']['status']=='not_found'
        if name=='sheet':
            assert meta['scene']['hands']=='absent' and 'vision' not in meta
        else:
            assert meta['scene']['hands']=='detected' and meta['vision']['candidates']>0
            if name=='alternate':
                intervals=meta['scene']['hand_ranges_s']
                assert len(intervals)==2 and intervals[0][1]<9<intervals[1][0]
                notes=read_json(out/'vision/fingering.json')['notes']
                times=[r['video_s'] for r in notes if r.get('finger') and r.get('score')]
                assert min(times)<6 and max(times)>12 and not any(6<=t<12 for t in times)
        print('PASS',name,meta['scene']['hands'],meta.get('vision',{}).get('candidates',0),flush=True)
    # A real printed score, moving bars and both hands share the same picture.
    # The score detector is optional when running this suite on a subset build.
    from importlib.util import find_spec
    from engine import NO_WINDOW
    from vision.scene import inspect_video
    from waterfall.tracker import extract
    from waterfall.alignment import assign
    from verify_waterfall import metric
    from waterfall_fixture import reference
    together=base/'together.mkv'
    subprocess.run([fixture_encoder(),'-nostdin','-v','error','-i',mixed,'-i',base/'paper.png',
                    '-filter_complex','[1:v]scale=960:-2,crop=960:90:0:170[p];[0:v][p]overlay=0:0[v]',
                    '-map','[v]','-an','-c:v','libx264','-preset','veryfast','-crf','23','-n',together],
                   creationflags=NO_WINDOW,check=True)
    scene=inspect_video(together)
    if find_spec('scorevideo'):
        assert scene.info['regions'],scene.info
    assert scene.info['hands']['status']=='detected' and scene.boards
    found=[]
    for (_,_,board),(rows,_) in zip(scene.boards,extract(together,scene,lambda _:None)):
        found.extend(assign(board,rows,[])[0])
    truth=reference(sorted((ROOT/'tests/vision/samples').glob('*.mid'))[0])
    metrics=metric(truth,found)
    assert metrics['f1']>.97,metrics
    print('PASS score, two hands and moving bars in one frame',metrics['matched'],len(truth),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,default=ROOT)
    parser.add_argument('--device',default='auto')
    parser.add_argument('--short',action='store_true')
    with TemporaryDirectory(prefix='bars-flow-',dir=ROOT/'.build') as tmp:
        check(parser.parse_args(),Path(tmp))
