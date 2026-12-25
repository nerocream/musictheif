"""Canonical single-video imports for public YouTube and Bilibili links."""
from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import unicodedata
import subprocess
import time
from urllib.parse import urlsplit,parse_qs,urljoin
from urllib.request import HTTPRedirectHandler,build_opener,Request
from urllib.error import HTTPError

from engine import DATA, NO_WINDOW, executable, fingerprint,MANIFEST

YT={'youtube.com','www.youtube.com','m.youtube.com','music.youtube.com','youtu.be','www.youtu.be',
    'www.youtube-nocookie.com','youtube-nocookie.com'}
BILI={'bilibili.com','www.bilibili.com','m.bilibili.com'}
SHORT={'b23.tv','www.b23.tv','bili2233.cn'}
URL=re.compile(r'(?:https?://|(?<![\w./@-])(?:(?:www|m|music)\.)?(?:youtube\.com|youtu\.be|bilibili\.com|b23\.tv)/)[^\s<>"，。、！？【】（）]+',re.I)
ERROR='请粘贴单条 YouTube 或 B 站视频链接，可含分 P。暂不导入主页、合集或播放列表。'


def score_title(title):
    text=''.join(c for c in title if unicodedata.category(c) not in {'Cf','Cc','Cs','So'}).strip()
    width=0
    for i,c in enumerate(text):
        width+=2 if unicodedata.east_asian_width(c) in 'WF' else 1
        if width>47:
            return text[:i].rstrip(' ·.,，。|-/')+'…'
    return text or 'Piano'


@dataclass(frozen=True)
class Link:
    site: str
    key: str
    url: str

    @property
    def name(self):
        return f'{self.site} · {self.key}'


def parse(value):
    text=str(value).strip()
    found=URL.findall(text)
    if len(found)!=1 or len(text)>8192:
        raise ValueError(ERROR)
    url=found[0].rstrip('.,;!)]}')
    if '://' not in url:
        url='https://'+url
    u=urlsplit(url)
    host=u.hostname
    if (u.username is not None or u.password is not None or u.port is not None or
            not host or u.netloc.lower()!=host or '\\' in url):
        raise ValueError(ERROR)
    parts=u.path.strip('/').split('/')
    query=parse_qs(u.query,max_num_fields=100)
    if host in YT:
        key=''
        if host in {'youtu.be','www.youtu.be'} and len(parts)==1:
            key=parts[0]
        elif parts==['watch'] and len(query.get('v',[]))==1:
            key=query['v'][0]
        elif len(parts)==2 and parts[0] in ('shorts','live','embed','v'):
            key=parts[1]
        if re.fullmatch(r'[a-zA-Z0-9_-]{11}',key):
            return Link('YouTube',key,'https://www.youtube.com/watch?v='+key)
    if host in BILI and len(parts)==2 and parts[0]=='video':
        key=parts[1]
        if re.fullmatch(r'BV[0-9A-Za-z]{10}|av[1-9][0-9]{0,18}',key,re.I):
            key=('BV' if key[:2].lower()=='bv' else 'av')+key[2:]
            page=query.get('p',['1'])
            if len(page)!=1 or not re.fullmatch(r'[1-9][0-9]{0,4}',page[0]):
                raise ValueError('B 站分 P 编号无效。')
            return Link('B站',key+'-P'+page[0],f'https://www.bilibili.com/video/{key}/?p={page[0]}')
    if host in SHORT and len(parts)==1 and re.fullmatch(r'[a-zA-Z0-9_-]{3,48}',parts[0]):
        return Link('B站短链',parts[0],'https://'+host+'/'+parts[0])
    raise ValueError(ERROR)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        return None


def expand(link):
    if link.site!='B站短链':
        return link
    # Never follow an unchecked short-link destination.
    client=build_opener(_NoRedirect())
    for _ in range(4):
        try:
            req=Request(link.url,headers={'User-Agent':'Mozilla/5.0'})
            with client.open(req,timeout=14):
                break
        except HTTPError as e:
            if e.code not in (301,302,303,307,308) or not e.headers.get('Location'):
                break
            url=urljoin(link.url,e.headers['Location'])
            e.close()
            link=parse(url)
            if link.site=='B站':
                return link
            if link.site!='B站短链':
                break
    raise ValueError('B 站短链未跳转到单个视频，请复制视频页完整链接。')


def _command(link,*,audio_only=False):
    binary,ffmpeg=executable('yt_dlp'),executable('ffmpeg')
    args=[binary,'--ignore-config','--no-plugin-dirs','--no-cache-dir','--no-remote-components',
          '--no-js-runtimes','--no-update','--ffmpeg-location',ffmpeg,
          '--no-playlist','--playlist-items','1','--match-filters','!is_live',
          '--no-mtime','--no-overwrites','--no-simulate','--windows-filenames',
          '--encoding','utf-8','--color','never','--progress','--newline',
          '--socket-timeout','20','--retries','2','--fragment-retries','2','--extractor-retries','1',
          '--abort-on-unavailable-fragments','--merge-output-format','mkv','--remux-video','mkv',
          '-f','ba/b' if audio_only else 'bv[height<=1080]+ba/b[height<=1080]/bv+ba/b/bv[height<=1080]/bv',
          '--print','before_dl:TITLE %(title)j',
          '--progress-template','download:PROGRESS %(info.vcodec)s|%(info.acodec)s|%(progress._percent_str)s %(progress._speed_str)s',
          '-o','source.%(ext)s']
    if link.site=='YouTube':
        # Some public videos list tracks that cannot actually be retrieved.
        # Verify both tracks before committing to a large transfer.
        args.extend(['--check-formats','--js-runtimes','deno:'+str(executable('deno'))])
    return args+['--',link.url]


def _explain(site,text):
    msg=text.lower()
    if 'sign in' in msg or 'confirm you' in msg or 'login' in msg or '登录' in msg:
        return f'{site} 要求登录或人机验证。选中失败行可关联已获授权的本地视频。'
    if 'paid' in msg or 'premium' in msg or 'members' in msg or 'drm' in msg:
        return f'{site} 此视频需要付费或受保护，无法公开导入。'
    if 'region' in msg or 'country' in msg or 'geographic' in msg:
        return f'{site} 当前地区无法访问这个视频。'
    if 'unavailable' in msg or 'private video' in msg or 'not available' in msg:
        return f'{site} 视频已失效或无法公开访问，请核对链接。'
    status=re.search(r'http(?: error)?[ :]+(403|412|429)\b',msg)
    if status:
        return f'{site} 限制了本次访问（HTTP {status[1]}），请稍后重试或关联本地视频。'
    if any(s in msg for s in ('timed out','connection','resolve','urlopen','network','certificate','proxy')):
        return f'{site} 网络连接失败，请检查本机网络后重试。'
    if 'live' in msg and 'filter' in msg:
        return '仅支持已发布的普通视频，不处理直播。'
    safe=re.sub(r'https?://\S+','[链接]',text.strip())
    return f'{site} 导入失败。'+(safe[-380:] or '请确认链接可公开播放，且包含画面和音轨。')


def _fetch(link,temp,emit,*,audio_only=False):
    title=link.name
    recent=deque(maxlen=6)
    stamp=0
    env=dict(os.environ,DENO_NO_UPDATE_CHECK='1',DENO_NO_PROMPT='1',
             DENO_DIR=str(DATA/'cache/deno'))
    with subprocess.Popen(_command(link,audio_only=audio_only),cwd=temp,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT,creationflags=NO_WINDOW,
                          env=env,text=True,encoding='utf8',errors='replace') as proc:
        for line in proc.stdout:
            line=line.strip()
            if line.startswith('TITLE '):
                try:
                    value=json.loads(line[6:])
                    if isinstance(value,str) and value.strip():
                        title=' '.join(value.split())[:120]
                except ValueError:
                    pass
                emit(f'正在导入 {link.site} · {title[:45]}')
            elif line.startswith('PROGRESS '):
                if time.monotonic()-stamp>.8:
                    fields=line[9:].split('|',2)
                    part='音轨' if fields[0]=='none' else '画面' if fields[1:2]==['none'] else '视频'
                    emit(f'{link.site} · 下载{part} {fields[-1][:40]}')
                    stamp=time.monotonic()
            else:
                recent.append(line)
        code=proc.wait()
    file=temp/'source.mkv'
    if code or not file.is_file():
        raise RuntimeError(_explain(link.site,'\n'.join(recent)))
    return file,title


def _probe(file,*,audio_only=False):
    cmd=[executable('ffmpeg'),'-nostdin','-v','error','-xerror','-protocol_whitelist','file',
         '-i',file,*(() if audio_only else ('-map','0:V:0')),
         '-map','0:a:0' if audio_only else '0:a:0?','-t','0.5','-f','null','-']
    test=subprocess.run(cmd,capture_output=True,timeout=60,creationflags=NO_WINDOW)
    if test.returncode:
        if audio_only:
            raise ValueError('没有找到可解码的钢琴音轨。')
        raise ValueError('无法解码导入的视频，请检查画面与音轨。')


def download(value,emit=print,*,root,audio_only=False):
    """Fetch a single video inside the empty directory owned by temporary_video."""
    link=expand(parse(value))
    folder=Path(root).resolve()
    if not folder.is_dir() or any(folder.iterdir()):
        raise ValueError('需要空的任务临时目录。')
    slug=('yt-' if link.site=='YouTube' else 'bili-')+link.key
    emit(f'正在连接 {link.site}，仅读取这一个视频…')
    if audio_only:
        emit('仅制谱，优先下载独立音轨…')
        src,title=_fetch(link,folder,emit,audio_only=True)
        emit('正在校验演奏音轨…')
    else:
        src,title=_fetch(link,folder,emit)
        emit('正在校验画面、音轨与文件完整性…')
    _probe(src,audio_only=audio_only)
    file=folder/(slug+'.mkv')
    src.rename(file)
    info=dict(site=link.site,id=link.key,url=link.url,title=title,method='download',
              sha256=fingerprint(file),yt_dlp=MANIFEST['yt_dlp']['version'])
    return file,info
