"""Reuse only a complete, verified local run. No extra media or results cache."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from engine import ROOT,NO_WINDOW,executable,fingerprint


def _digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,ensure_ascii=False,
                          separators=(',',':')).encode('utf8')).hexdigest()


@lru_cache(maxsize=1)
def build():
    sources=[ROOT/'config/components.json',*sorted((ROOT/'app').rglob('*.py'))]
    return _digest([sys.version,str(Path(sys.executable).resolve()),
                    [(str(f.relative_to(ROOT)),fingerprint(f)) for f in sources]])


def stream_identity(source,*,audio_only=False):
    # Container IDs and creation dates can change on every remux. The framehash
    # muxer includes each stream's timebase, packet times, sizes and hashes.
    args=[executable('ffmpeg'),'-v','error','-nostdin','-protocol_whitelist','file',
          '-copyts','-i',str(source),*(() if audio_only else ('-map','0:V:0')),
          '-map','0:a:0' if audio_only else '0:a:0?','-c','copy',
          '-f','framehash','-hash','sha256','pipe:1']
    with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                          creationflags=NO_WINDOW) as proc:
        try:
            digest=hashlib.file_digest(proc.stdout,'sha256').hexdigest()
            if proc.wait(timeout=30):
                return None
            return digest
        finally:
            if proc.poll() is None:
                proc.kill()


def _stamp(path):
    st=path.stat()
    return st.st_size,st.st_mtime_ns,st.st_ctime_ns


def local_only(cloud):
    if cloud is False:
        return True
    if cloud is not None:
        return False
    from responses import read_settings
    cfg=read_settings().validate()
    return not cfg.enabled or not cfg.endpoint or (
        cfg.endpoint.rstrip('/')=='https://api.openai.com/v1/responses' and not cfg.model)


def signature(src,origin,visual,mode,title,device,compare,feedback,cloud,cloud_music,calibration,offset,
              *,fingers=True,bars=False,bar_calibration=None,sheet=False,reference_midi=None):
    if (cloud_music or calibration is not None or offset is not None or
            (visual is not None and fingers and not local_only(cloud))):
        return None
    def identify(path):
        before=_stamp(path)
        content=fingerprint(path)
        if _stamp(path)!=before:
            raise ValueError('文件正在被修改。')
        return [str(path),content,before]
    if origin and origin.get('temporary'):
        audio_only=origin.get('audio_only',False)
        identity=stream_identity(src,audio_only=audio_only)
        stream=origin.get('audio_sha256' if audio_only else 'stream_sha256')
        if not identity or not stream:
            return None
        original=[origin.get('site'),origin.get('id'),origin.get('url'),stream,identity]
    else:
        original=[identify(src),origin and origin.get('url')]
    picture=identify(visual) if visual and visual!=src else bool(visual)
    return _digest([build(),original,mode,title,device,picture,compare,feedback,
                    bool((mode=='pdf' or visual) and fingers),bars,bar_calibration,sheet,
                    identify(reference_midi) if reference_midi is not None else None,
                    'off' if cloud is False else 'automatic'])


_FILES=('score.musicxml','score.mscz','score.pdf','score.mid','performance.mid',
        'fingering_draft.musicxml','fingering_draft.mscz','fingering_draft.pdf',
        'audio/comparison.json','analysis/layout.json','analysis/report.json',
        'analysis/duet.musicxml','analysis/duet.mid','analysis/notes.json','analysis/review.json',
        'analysis/frames.csv','analysis/score.npz','analysis/articulation.json',
        'analysis/musical.json','analysis/feedback.json','vision/alignment.json',
        'vision/calibration.json','vision/keyboard.jpg','vision/visibility.json',
        'vision/fingering.json','vision/differences.csv','vision/review.csv',
        'vision/visual_notes.csv','vision/localization.json','feedback/result.json',
        'waterfall/visual.mid','waterfall/scene.json','waterfall/events.json','waterfall/comparison.json',
        'scorevideo/score.musicxml','scorevideo/score.mscz','scorevideo/score.pdf','scorevideo/score.mid',
        'scorevideo/result.json','scorevideo/evidence.zip',
        'feedback/score.musicxml','feedback/score.mscz','feedback/score.pdf','feedback/score.mid')


def _published(folder):
    # Never open user-defined paths from a previous report. Manual drafts, labels
    # and revisions are user work and intentionally excluded from this list.
    files={}
    for name in _FILES:
        path=folder/name
        if path.is_file():
            if not path.resolve().is_relative_to(folder):
                raise ValueError('输出文件指向另一个任务。')
            files[name]=fingerprint(path)
    return _digest(files)


def _success(meta):
    return (meta.get('status')=='complete' and meta.get('vision',{}).get('status','ready')=='ready'
            and meta.get('scene',{}).get('status')!='fallback'
            and meta.get('waterfall',{}).get('status') not in ('pending','fallback')
            and meta.get('scorevideo',{}).get('status')!='fallback'
            and meta.get('scorevideo',{}).get('performance',{}).get('status')!='skipped'
            and (meta.get('vision') or {}).get('mediapipe',{}).get('status')!='fallback'
            and meta.get('music',{}).get('status','ready')=='ready'
            and meta.get('feedback',{}).get('status')!='skipped'
            and (meta.get('mode')!='media' or meta.get('visual_only') or meta.get('sheet_only') or not meta.get('compare')
                 or meta.get('comparison',{}).get('comparison')=='ready'))


def _record(meta):
    return _digest({k:meta.get(k) for k in ('title','device','source','mode','origin','performance',
                                           'comparison','score','music','vision','feedback','duet',
                                           'scene','waterfall','visual_only','fingering','scorevideo','sheet_only',
                                           'requested')})


def publish(meta,folder,key):
    if key and _success(meta):
        meta['reuse']=dict(input=key,files=_published(folder),record=_record(meta))


def find(parent,key):
    if not key or not parent.is_dir():
        return None
    for path in sorted(parent.iterdir(),reverse=True):
        if not re.fullmatch(r'\d{8}-\d{6}-[a-z0-9]+(?:-\d+)?',path.name):
            continue
        try:
            folder=path.resolve()
            run=folder/'run.json'
            if (folder!=path or not run.is_file() or run.is_symlink() or run.stat().st_size>1024*1024):
                continue
            meta=json.loads(run.read_text(encoding='utf8'))
            mark=meta.get('reuse') or {}
            if mark.get('input')!=key or not _success(meta):
                continue
            if (meta.get('origin') or {}).get('temporary') and not meta.get('video_removed'):
                continue
            if (str(folder)==meta.get('output') and mark.get('record')==_record(meta) and
                    mark.get('files')==_published(folder)):
                return folder
            return None
        except (OSError,ValueError,TypeError,AttributeError):
            continue
    return None
