"""Offline regression. Use supplied project PDFs, MIDI, clips and isolated copies."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[2]


def geometry(folder,base):
    import cv2
    import numpy as np
    import pypdfium2 as pdf
    from scorevideo.capture import collect
    from scorevideo.detect import systems
    cv2.setNumThreads(2)
    doc=pdf.PdfDocument(folder/'score.pdf')
    try:a,b=[doc[i].render(scale=1.28).to_numpy().copy() for i in (0,1)]
    finally:doc.close()
    def read(images,expected):
        with TemporaryDirectory(dir=base) as directory:
            path=Path(directory)
            rows,stats=collect(((i*.4,pic) for i,pic in enumerate(images)),path)
            assert len(rows)==expected and not any(r.get('cut') for r in rows),(expected,stats)
            return rows,stats,[(path/r['file']).read_bytes() for r in rows]
    def cursor(i):
        pic=a.copy()
        pic[:,190+i*16:193+i*16]=[246,140,72]
        return pic
    blank=np.full_like(a,248)
    for y in range(80,148,14):blank[y:y+1]=30
    assert not systems(blank)
    x,s,static=read([a]*5,6)
    assert s['layout_scans']==1
    read([cursor(i) for i in range(5)]+[b]*3,12)
    read([a]*3+[np.vstack((b[:537],a[537:]))]*3+[b]*3,12)
    read([np.hstack((a,a))]*3,12)
    read([255-a]*3,6)
    r,_,data=read([a]*3+[b]*3+[a]*3,18)
    assert data[:6]==data[12:] and r[12]['start_s']>r[0]['end_s']
    r,stats,_=read([a[y:y+540] for y in range(0,535,28)],6)
    assert stats['fragments']>0 and any(t['positions'] for t in r)
    r,stats,data=read([a[114:301,x:x+440] for x in range(70,301,14)],1)
    assert r[0]['frames']==17 and r[0]['scroll'] and data[0]==static[0]
    print('PASS 2 pages, half-page refresh, repeated/parallel rows, dark, vertical, pixel-exact horizontal')


def vertical(folder,base):
    """Check exact onsets against a supplied score, including a tied anticipation."""
    from collections import Counter
    from fractions import Fraction
    import pypdfium2 as pdf
    from scoreedit import Notation
    from scorevideo.capture import collect
    from scorevideo.notation import decode
    from scorevideo.workflow import _infer
    doc=pdf.PdfDocument(folder/'score.pdf')
    try:page=doc[0].render(scale=1.28).to_numpy().copy()
    finally:doc.close()
    work=base/'vertical'
    work.mkdir()
    rows,_=collect(((i*.4,page[y:y+540]) for i,y in enumerate(range(0,535,28))),work)
    rows=_infer(work,rows,lambda _:None)
    raw=work/'raw.musicxml'
    xml,bars,notes=decode(raw,deepcopy(rows),'vertical')
    assert len(bars)==19 and len(notes)==424 and all(b['length']==4 for b in bars)
    assert not any('_shipu' in n.attrib for n in xml.iter('note'))
    def events(root):
        s=Notation(root)
        return Counter((n.bar,Fraction(n.start,ctx.divisions),n.midi,n.staff,Fraction(n.length,ctx.divisions))
                       for group,ctx in zip(s.by_bar[:19],s.contexts)
                       for n in group if not n.rest)
    assert events(xml)==events(ET.parse(folder/'score.musicxml').getroot())
    # No inferred repair when evidence is ambiguous, or a rest is explicit.
    if bars[15]['issues']:
        assert '延音起点' in bars[15]['issues'][0]
        assert bars[16]['q']==64 and sum(bool(b['issues']) for b in bars)==1
        def check(path,meta):
            xml,bars,_=decode(path,deepcopy(meta),'guard')
            assert bars[15]['length']==4.25 and '小节时值与拍号不符' in bars[15]['issues']
            assert len(xml.findall('part/measure')[15].findall('forward'))>=3
        unclear=deepcopy(rows)
        unclear[4]['weak']=True
        check(raw,unclear)
        unclear=deepcopy(rows)
        unclear[0]['explicit_meter']=False
        check(raw,unclear)
        def modify(variant):
            root=ET.parse(raw,parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True)))
            bar=root.findall('part/measure')[15]
            if variant=='no-position':
                for n in bar.findall('note'):
                    for e in list(n):
                        if e.tag is ET.Comment:n.remove(e)
            elif variant=='no-tie':
                for n in bar.findall('note'):
                    for elem in n.findall('tie'):n.remove(elem)
                    for elem in n.findall('notations/tied'):n.find('notations').remove(elem)
            else:
                f=bar.findall('forward')[-1]
                f.tag='note'
                f.insert(0,ET.Element('rest'))
                ET.SubElement(f,'voice').text='5'
                ET.SubElement(f,'staff').text='2'
            path=work/(variant+'.musicxml')
            root.write(path,encoding='utf-8',xml_declaration=True)
            check(path,rows)
        for variant in ('no-position','no-tie','explicit-rest'):modify(variant)
    print('PASS vertical, 19 bars and 424 exact events, optical tie and rest safeguards')


def scrolling(spring,base):
    """A moving source with a fixed clef, long enough to require several joins."""
    import cv2
    import numpy as np
    import pypdfium2 as pdf
    from scorevideo.capture import collect,observe
    from scorevideo.timing import _bpm
    from scorevideo.notation import decode
    from scorevideo.workflow import _infer
    from scorevideo.alignment import compare,midi_notes
    doc=pdf.PdfDocument(spring/'score.pdf')
    try:page=doc[0].render(scale=1.61).to_numpy().copy()
    finally:doc.close()
    shots=list(observe(0,page))
    assert _bpm(shots[0].image,shots[0].y,shots[0].row.space)==96
    assert all(_bpm(r.image,r.y,r.row.space) is None for r in shots[1:])
    inverted=next(observe(0,255-page))
    assert _bpm(inverted.image,inverted.y,inverted.row.space)==96
    paper=np.hstack([x.image[:203,65:len(x.image[0])-(29 if i<3 else 0)] for i,x in enumerate(shots)])
    head=shots[0].image[:203,:65]
    end=paper.shape[1]-495
    def sample(x):
        return cv2.cvtColor(np.hstack((head,paper[:,x:x+495])),cv2.COLOR_GRAY2BGR)
    out=base/'panorama'
    out.mkdir()
    positions=list(range(0,end,30))+[end]
    rows,stats=collect(((i*.4,sample(x)) for i,x in enumerate(positions)),out)
    assert stats['scrolling']==4 and stats['unreadable_samples']==0 and len(rows)==4
    assert all(r['header'] for r in rows[1:])
    rows=_infer(out,rows,lambda _:None)
    _,bars,notes=decode(out/'raw.musicxml',rows,'test')
    assert len(bars)==16 and len(notes)==181 and not any(b['issues'] for b in bars)
    assert compare(bars,notes,midi_notes(spring/'performance.mid'),'audio')['matched']==181
    print('PASS scrolling with fixed header, double barline, 89 frames and all 181 attacks')


def combined(spring,base,device):
    from engine import fingerprint
    from pipeline import process
    from sheet_fixture import stack_score
    from waterfall_fixture import draw
    clip=base/'bars.mkv'
    draw(clip,audio=True)
    mixed=base/'both.mkv'
    stack_score(spring/'score.pdf',clip,mixed)
    before=fingerprint(mixed)
    result=process(mixed,base=base/'combined',device=device,sheet=True,vision=True,waterfall=True,
                   cloud=False,feedback=False,compare=False,emit=lambda _:None)
    meta=json.loads((result/'run.json').read_text('utf8'))
    info=meta['scorevideo']
    assert meta['scene']['hands']=='absent' and 'vision' not in meta
    assert info['score']['bars']==16 and info['clock_source']=='audio'
    for key in ('audio','waterfall'):
        m=info['compared'][key]
        assert m['status']=='aligned' and m['matched']==m['total']==181
    assert fingerprint(mixed)==before
    print('PASS independent printed bars, sound and waterfall, no full hand tracking')
    return result


def flow(spring,base,device):
    from engine import fingerprint
    from pipeline import process
    from scoreedit import Score
    from scorevideo.clock import reference
    from scorevideo.alignment import compare
    from pianoplayer import Timeline
    from sheet_fixture import make
    from ui.removal import _check_contents
    from ui.sheetreview import edition
    options=dict(vision=False,sheet=True,waterfall=False,device=device,feedback=False,cloud=False,
                 compare=False,base=base/'jobs',emit=lambda _:None)
    original=spring/'score.pdf'
    silent=base/'silent.mkv'
    make(original,silent)
    before=[fingerprint(p) for p in (original,silent)]
    link='https://www.bilibili.com/video/BV1Test00003/?p=1'
    video_files=[]
    def fetch(url,emit,root,*,audio_only=False):
        assert url==link and not audio_only
        dest=root/'local.mkv'
        shutil.copyfile(silent,dest)
        video_files.append(dest)
        return dest,dict(method='download',site='B站',id='BV1Test00003-P1',url=url,
                         title='画面测试',sha256=fingerprint(dest))
    def verify(root,primary):
        meta=json.loads((root/'run.json').read_text('utf8'))
        info,stem=edition(root,meta)
        assert info['status']=='ready' and stem and info['primary']==primary
        assert info['printed_bpm']==96 and info['score']['bars']==16
        assert info['score']['xml_notes']==181 and info['cursor_bars']>0 and not info['fingers']
        assert meta['scene']['hands']=='off' and 'vision' not in meta
        assert bool(meta.get('sheet_only'))==primary
        assert (root/'performance.mid').exists()!=primary
        assert all(stem.with_suffix(ext).stat().st_size>0 for ext in ('.mscz','.pdf','.mid','.musicxml'))
        assert not any(p.suffix in ('.mkv','.mp4','.png','.wav') for p in root.rglob('*'))
        report=json.loads((root/'scorevideo/result.json').read_text('utf8'))
        assert report['manual_only'] and len(report['bars'])==16
        assert not any(b['issues'] for b in report['bars'])
        assert len(ET.parse(stem.with_suffix('.musicxml')).findall('.//sound[@tempo]'))==1
        _check_contents(root,meta)
        return meta,info,stem,report
    with (patch('pipeline.download',fetch),patch('pipeline.setup',side_effect=AssertionError),
          patch('vision.scene._probe_hands',side_effect=AssertionError)):
        root=process(link,**options)
        meta,info,stem,report=verify(root,True)
        assert meta['video_removed'] and 'scorevideo.digits' not in sys.modules
        assert not info.get('clock_source') and not Timeline.printed(stem.with_suffix('.musicxml')).clock_source
        assert process(link,**options)==root and len(video_files)==2
        for failure in (ValueError('unreadable'),KeyboardInterrupt()):
            with patch('scorevideo.workflow.recognize',side_effect=failure):
                try:process(link,reuse=False,**options)
                except (ValueError,KeyboardInterrupt):pass
                else:raise AssertionError('test failure was hidden')
        assert len(video_files)==4 and not any(p.parent.exists() for p in video_files)
    assert not list(base.glob('sheet-*'))
    silent_job=root
    print('PASS silent screen, no hand/torch, sparse printed tempo, reuse, link cleanup on success/error/cancel')
    midi=spring/'performance.mid'
    digest=fingerprint(midi)
    root=process(midi,video=silent,**options)
    meta,info,stem,report=verify(root,False)
    assert info['compared']['audio']['matched']==181 and info['clock_source']=='audio'
    optical=stem.parent
    xml=stem.with_suffix('.musicxml')
    assert Timeline.printed(xml).clock_source==Timeline(Score(optical)).clock_source=='audio'
    assert abs(Timeline.printed(xml).duration-40)<.06
    bars=deepcopy(report['bars'])
    bars[5]['audio']['start_s']+=1
    assert reference(bars,info['compared']) is None
    assert compare(deepcopy(report['bars']),deepcopy(report['notes']),[],'other')['status']=='mismatch'
    # Verify that an independent edit exports only in the selected edition.
    originals=[root/'score.musicxml',root/'score.mscz',root/'performance.mid',xml]
    protected=list(map(fingerprint,originals))
    model=Score(optical)
    note=next(n for n in model.notes.values() if n.simple and not n.rest)
    model.set_finger(note.uid,'R2')
    revision=model.export()
    assert revision.parent==optical/'revisions' and (revision/'score.pdf').exists()
    assert not (root/'editing').exists() and not (root/'revisions').exists()
    _check_contents(root,meta)
    assert process(midi,video=silent,**options)==root and revision.exists()
    assert protected==list(map(fingerprint,originals))
    extra=revision/'private.txt'
    extra.write_text('User file','utf8')
    try:_check_contents(root,meta)
    except ValueError:pass
    else:raise AssertionError('deletion allowed with an extra user file')
    (optical/'result.json').write_text('{}','utf8')
    assert edition(root,meta)[1] is None and Timeline.printed(xml).clock_source is None
    assert before==[fingerprint(p) for p in (original,silent)] and fingerprint(midi)==digest
    print('PASS MIDI pair, alignment, mismatch, independent revision, protected removal, tamper fallback')
    return silent_job


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--app',type=Path,default=ROOT)
    p.add_argument('--imperial',type=Path)
    p.add_argument('--spring',type=Path)
    p.add_argument('--device',default='auto')
    p.add_argument('--extended',action='store_true')
    p.add_argument('--ui',action='store_true',help='Check both rendered jobs in a new isolated desktop process')
    opt=p.parse_args()
    if opt.ui:opt.extended=True
    if opt.extended and not opt.spring:p.error('--extended requires --spring')
    sys.path[:0]=[str(opt.app.resolve()/'app'),str(ROOT/'tests/vision')]
    with TemporaryDirectory(prefix='screen-test-',dir=ROOT/'.build') as tmp:
        base=Path(tmp)
        os.environ.update(PIANOSCORE_DATA=tmp,SHIPU_JOB_TEMP=tmp,QT_QPA_PLATFORM='offscreen')
        if opt.imperial:geometry(opt.imperial.resolve(),base)
        if opt.spring:silent_job=flow(opt.spring.resolve(),base,opt.device)
        if opt.extended:
            if opt.imperial:vertical(opt.imperial.resolve(),base)
            scrolling(opt.spring.resolve(),base)
            combined_job=combined(opt.spring.resolve(),base,opt.device)
            if opt.ui:
                import subprocess
                subprocess.run([sys.executable,'-I','-B','-X','utf8',ROOT/'tests/vision/test_scorevideo_ui.py',
                                '--app',opt.app.resolve(),'--silent',silent_job,'--combined',combined_job],
                               check=True,timeout=240)
        if not opt.imperial and not opt.spring:
            from test_piano import exercise
            flow(exercise(base),base,opt.device)
