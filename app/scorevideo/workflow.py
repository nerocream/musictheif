"""Local score-video edition. Every comparison is advisory, never an edit to audio."""
import json
from contextlib import contextmanager,nullcontext
from concurrent.futures import wait
from threading import Event
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from report_privacy import error_report
import xml.etree.ElementTree as ET
import zipfile

from engine import NO_WINDOW, fingerprint
from fingering.review import read_json, save_json

FILES=('result.json','evidence.zip','score.musicxml','score.mid','score.pdf','score.mscz',
       'musescore.log','diagnostic.log')


def _infer(work,rows,emit):
    save_json(work/'strips.json',rows)
    cmd=[sys.executable,'-I','-B','-X','utf8','-u',str(Path(__file__).with_name('reader.py').resolve())]
    with (work/'reader.log').open('wb') as log:
        with subprocess.Popen(cmd,cwd=work,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=log,creationflags=NO_WINDOW) as child:
            try:
                for line in child.stdout:
                    text=line.decode('utf8','replace').strip()
                    if text.startswith('谱行 '):emit('homr · '+text)
                status=child.wait(timeout=45)
            finally:
                if child.poll() is None:child.kill()
    if status or not (work/'read.json').is_file():
        problem=(work/'reader.log').read_text('utf8',errors='replace')[-700:]
        raise RuntimeError('本地 homr 未能完成识谱。'+problem)
    doc=read_json(work/'read.json')
    if not (work/'raw.musicxml').is_file():
        raise ValueError('五线谱过小、模糊或被遮挡，没有读到有效音符。')
    return doc['rows']


def _previews(work,dest,rows):
    # Save only the cropped staff strips, at limited resolution. No source
    # video, keyboard, whole frame, OMR cache or OCR debug images.
    import cv2
    import numpy as np
    total=0
    with zipfile.ZipFile(dest,'x') as archive:
        for j,row in enumerate(rows):
            image=cv2.imdecode(np.frombuffer((work/row.pop('file')).read_bytes(),np.uint8),0)
            h,w=image.shape
            row.update(width=w,height=h)
            scale=min(1.,1280/w,400/h)
            if scale<1:
                image=cv2.resize(image,(round(w*scale),round(h*scale)),interpolation=cv2.INTER_AREA)
            ok,encoded=cv2.imencode('.png',image,[cv2.IMWRITE_PNG_COMPRESSION,5])
            if ok and total+len(encoded)<24*1024*1024:
                archive.writestr(f'{j}.png',encoded.tobytes())
                total+=len(encoded)
                row['preview']=True


def _compare(folder,meta,bars,notes):
    from .alignment import compare,midi_notes
    evidence={}
    for name,path in [('audio',folder/'performance.mid'),('waterfall',folder/'waterfall/visual.mid')]:
        if not path.is_file() or (name=='audio' and meta.get('visual_only')):continue
        try:
            evidence[name]=compare(bars,notes,midi_notes(path),name)
            evidence[name]['sha256']=fingerprint(path)
        except Exception as exc:
            evidence[name]=dict(status='unavailable',reason=type(exc).__name__)
            for b in bars:b.pop(name,None)
            for n in notes:n.pop(name+'_s',None)
    return evidence


def publish_report(folder,meta,report):
    """Bind the independent optical reading to the finalized base edition."""
    info=report['summary']
    info['base_sha256']=fingerprint(folder/'score.musicxml')
    path=folder/'scorevideo/result.json'
    save_json(path,report)
    meta['scorevideo']=dict(info,report_sha256=fingerprint(path))


def _scratch():
    return tempfile.TemporaryDirectory(prefix='sheet-',dir=os.environ.get('SHIPU_JOB_TEMP'))


def _read(source,scene,work,emit):
    from .capture import capture
    rows,stats=capture(source,scene,work,emit)
    if not rows:raise ValueError('未找到清晰、稳定的数字五线谱。')
    return _infer(work,rows,emit),stats


@contextmanager
def prefetch(source,scene,emit,submit):
    """Read the local staff strips only. No access to job metadata or outputs."""
    with _scratch() as temp:
        work=Path(temp)
        stop=Event()
        def progress(text):
            if stop.is_set():
                raise InterruptedError('制谱任务已结束。')
            emit(text)
        future=submit(_read,source,scene,work,progress)
        try:
            yield work,future
        finally:
            stop.set()
            if not future.cancel():
                wait([future])


def recognize(source,scene,folder,meta,emit,*,primary=False,fingers=False,defer=False,pending=None):
    from .notation import decode
    from .timing import printed as read_tempo,cursor_times
    from .clock import reference
    from engrave import render
    dest=folder/'scorevideo'
    dest.mkdir(exist_ok=True)
    target=folder if primary else dest
    with (_scratch() if pending is None else nullcontext(pending[0])) as temp:
        work=Path(temp)
        rows,stats=(_read(source,scene,work,emit) if pending is None else pending[1].result())
        xml,bars,notes=decode(work/'raw.musicxml',rows,meta['title'])
        bpm=read_tempo(work,rows,xml)
        printed=[]
        if fingers:
            from .digits import candidates
            printed=candidates(work,rows,notes,xml)
        emit('按小节核对画面、演奏与音条…')
        comparisons=_compare(folder,meta,bars,notes)
        for bar in bars:
            for name,label in [('audio','演奏'),('waterfall','音条')]:
                match=bar.get(name)
                if match and (match['missing'] or match['extra']):
                    bar['issues'].append('与'+label+'有差异')
        _previews(work,dest/'evidence.zip',rows)
        cursor_times(rows,bars,notes)
        xml_path=target/'score.musicxml'
        with xml_path.open('xb') as fp:
            ET.ElementTree(xml).write(fp,encoding='utf-8',xml_declaration=True)
        edition=render(target,emit,expected_fingers=len(printed) if printed else None,include_midi=True)
        for number in edition.get('checked_import_bars',()):
            bars[number-1]['issues'].append('已核对声部与连音组，请对照画面确认')
        if (edition['project_bars']!=len(bars) or edition['project_staves']>2
                or edition['project_staves']<max(n['staff'] for n in notes)):
            raise ValueError('MuseScore 导入后小节或谱表结构发生变化，请检查画面。')
        # render() verifies playback before publishing. This MIDI is never
        # used as a recorded reference to validate its own source notation.
        skipped=sum(bool(r.get('skip')) for r in rows)
        info=dict(status='partial' if skipped or stats['unstable'] else 'ready',
                  engine='homr 1.0.0',primary=primary,xml_sha256=fingerprint(xml_path),
                  score=edition,stats=stats,
                  evidence_sha256=fingerprint(dest/'evidence.zip'),
                  clock_source=None if primary or skipped or stats['unstable'] else reference(bars,comparisons),
                  compared=comparisons,skipped=skipped,issues=sum(bool(b['issues']) for b in bars),
                  fingers=len(printed),fingers_requested=bool(fingers),printed_bpm=bpm,
                  cursor_bars=sum(bool(b.get('cursor_s')) for b in bars))
        report=dict(schema=1,summary=info,bars=bars,notes=notes,rows=rows,printed=printed,manual_only=True)
        if primary or not defer:publish_report(folder,meta,report)
        if primary:meta.update(score=edition,sheet_only=True,fingering=False)
        partial=f'，{skipped} 行未读出' if skipped else ''
        emit(f"画面识谱 · {len(bars)} 小节，{len(notes)} 个音符，{info['issues']} 小节待核对{partial}。")
        return report if defer and not primary else info


def log_error(folder,meta,emit,exc):
    dest=folder/'scorevideo'
    dest.mkdir(exist_ok=True)
    (dest/'diagnostic.log').write_text(error_report(),encoding='utf8')
    reason=str(exc).splitlines()[0][:164] if str(exc) else '画面谱未能还原。'
    meta['scorevideo']=dict(status='fallback',reason=reason)
    emit('画面识谱未完成。'+reason)
