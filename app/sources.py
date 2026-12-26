"""Short-lived video imports. Never remove or rewrite a file selected by the user."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from engine import executable,fingerprint,NO_WINDOW
from links import download,parse,expand,_probe


def stream_hash(path,*,audio=False):
    """Hash one stream. Only an explicitly missing audio track is silent (empty string)."""
    args=[executable('ffmpeg'),'-v','error','-nostdin','-protocol_whitelist','file',
          '-i',str(Path(path).resolve()),'-map','0:a:0' if audio else '0:V:0','-c','copy',
          '-f','hash','-hash','sha256','pipe:1']
    try:
        job=subprocess.run(args,capture_output=True,timeout=100,creationflags=NO_WINDOW)
    except (OSError,subprocess.TimeoutExpired):
        return None
    if job.returncode:
        if audio and b'matches no streams' in job.stderr.lower():
            return ''
        return None
    digest=job.stdout.decode('ascii','ignore').strip().partition('=')[-1].lower()
    return digest if len(digest)==64 and all(c in '0123456789abcdef' for c in digest) else None


def project_video(meta):
    # On paired imports the primary source is an audio file or MIDI.
    for key in ('vision','scene'):
        info=meta.get(key)
        if isinstance(info,dict):
            video=info.get('video')
            if isinstance(video,str) and video and '\0' not in video:return Path(video)
    return Path(meta.get('source') or '')


def can_fetch(meta):
    origin=meta.get('origin')
    if not isinstance(origin,dict) or origin.get('method')!='download':return False
    try:
        item=parse(origin.get('url',''))
        return item.site=='B站' and item.key==origin.get('id') and item.site==origin.get('site')
    except (ValueError,TypeError):
        return False


def verify_again(path,origin):
    if origin.get('sha256') and fingerprint(path)==origin['sha256']:return
    if origin.get('audio_only'):
        # A later request for fingers may obtain a new video track. Require
        # the original compressed audio stream before reusing the performance.
        if origin.get('audio_sha256') and stream_hash(path,audio=True)==origin['audio_sha256']:return
        raise ValueError('原链接的音轨已改变，无法复用这份乐谱。请勾选识别指法后重新导入。')
    if origin.get('stream_sha256') and stream_hash(path)==origin['stream_sha256']:
        if 'audio_sha256' in origin:
            audio=stream_hash(path,audio=True)
            if audio is None or origin['audio_sha256'] is None:
                raise ValueError('未能核验录像的音轨，请重新导入视频。')
            if audio!=origin['audio_sha256']:
                raise ValueError('画面相同，但音轨已改变。请重新导入视频。')
        return
    raise ValueError('这份录像与首次识别的画面不一致。请重新分析画面，以免指法错位。')


@contextmanager
def temporary_video(value,emit=print,local=None,*,fetch=None,verify=None,audio_only=False):
    """Each download belongs to one job. A second app window cannot unlink it."""
    link=parse(value)
    if local:
        path=Path(local).resolve()
        if not path.is_file():raise ValueError('所选录像不存在。')
        _probe(path,audio_only=audio_only)
        link=expand(link)
        item=dict(site=link.site,id=link.key,url=link.url,title=path.stem,
                  method='local',sha256=fingerprint(path),yt_dlp=None)
        emit('直接使用所选录像，不额外保存副本。')
        yield path,item
        return
    # With a GUI worker the parent owns an outer, empty temporary directory.
    # If the user cancels during a transfer the parent still removes its files.
    parent=os.environ.get('SHIPU_JOB_TEMP') or None
    with TemporaryDirectory(prefix='shipu-video-',dir=parent) as folder:
        opts={'audio_only':True} if audio_only else {}
        path,item=(fetch or download)(link.url,emit,root=Path(folder),**opts)
        path=Path(path).resolve()
        if not path.is_relative_to(Path(folder).resolve()):
            raise ValueError('没有在本次任务的临时目录中找到下载文件。')
        if verify:verify_again(path,verify)
        if audio_only:
            item=dict(item,audio_only=True,audio_sha256=stream_hash(path,audio=True),temporary=True)
        else:
            item=dict(item,stream_sha256=stream_hash(path),temporary=True)
        yield path,item
    emit('本次下载的临时音轨已清理。' if audio_only else '本次下载的临时视频已清理。')


def mark_released(folder):
    from fingering.review import read_json,save_json
    path=Path(folder)/'run.json'
    data=read_json(path)
    if data.get('video_removed'):
        return
    data['video_removed']=True
    save_json(path,data)
