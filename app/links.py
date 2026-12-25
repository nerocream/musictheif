"""Canonical single-video imports for public YouTube and Bilibili links."""
from collections import deque
from dataclasses import dataclass
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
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
_DOMAINS='|'.join(map(re.escape,sorted(YT|BILI|SHORT,key=len,reverse=True)))
URL=re.compile(r'(?:https?://|(?<![\w./@-])(?:'+_DOMAINS+
               r')/)[^\s<>"，。、！？【】（）「」『』“”‘’\u200b\ufeff]+',re.I)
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


def _parts(url):
    try:
        u=urlsplit(url)
        if (u.scheme not in ('http','https') or u.username is not None or u.password is not None or
                u.port is not None or not u.hostname or u.netloc.lower()!=u.hostname or '\\' in url):
            raise ValueError
        return u.hostname,u.path.strip('/').split('/'),parse_qs(
            u.query,keep_blank_values=True,max_num_fields=100)
    except ValueError:
        raise ValueError(ERROR) from None


def parse(value):
    text=str(value).strip()
    if len(text)>8192:
        raise ValueError(ERROR)
    # Split punctuation between two shared links before identifying a single target.
    text=re.sub(r'[,;|](?=(?:https?://|(?:'+_DOMAINS+r')/))',' ',text,flags=re.I)
    found=URL.findall(text)
    if len(found)!=1 or len(re.findall(r'https?://',text,re.I))>1:
        raise ValueError(ERROR)
    url=found[0].rstrip(".,;!)]}'").replace('&amp;','&')
    if not re.match('https?://',url,re.I):
        url='https://'+url
    host,parts,query=_parts(url)
    if host in YT and parts==['attribution_link']:
        # YouTube share wrappers contain an encoded relative watch URL. Never
        # follow a supplied destination or make a request to expand the wrapper.
        targets=query.get('u',[])
        if len(targets)!=1 or 'v' in query or not targets[0].startswith('/watch?'):
            raise ValueError(ERROR)
        host,parts,query=_parts('https://www.youtube.com'+targets[0])
    if host in YT:
        key=''
        if parts!=['watch'] and 'v' in query:
            raise ValueError(ERROR)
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


def _command(link,*,audio_only=False,combined=False):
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
        if combined:
            # One public A/V stream avoids an incompatible two-track merge.
            args[args.index('-f')+1]='b[height<=1080]/b'
        # Some public videos list tracks that cannot actually be retrieved.
        # Verify both tracks before committing to a large transfer.
        args.extend(['--check-formats','--js-runtimes','deno:'+str(executable('deno'))])
    return args+['--',link.url]


def _failure(text):
    # Earlier warnings (especially about unavailable subtitles or formats) can
    # be unrelated to the final failure. Keep explicit access errors decisive.
    lines=text.lower().splitlines()
    errors=[line for line in lines if line.startswith('error:')]
    last=errors[-1] if errors else (lines[-1] if lines else '')
    for msg in (last,'\n'.join(lines)):
        if any(s in msg for s in ('sign in','confirm you','login','登录','authentication required')):
            return 'login'
        if any(s in msg for s in ('members-only','members only','premium only','paid content','drm','purchase this')):
            return 'protected'
        if any(s in msg for s in ('your region','your country','geographic','geo-restricted')):
            return 'region'
        status=re.search(r'http(?: error)?[ :]+(401|403|404|410|412|429|5\d\d)\b',msg)
        if status:
            return status[1]
    msg=last or '\n'.join(lines)
    if any(s in msg for s in ('getaddrinfo','name resolution','resolve host','name or service not known','dns')):
        return 'dns'
    if any(s in msg for s in ('ssl','tls','certificate')):
        return 'tls'
    if any(s in msg for s in ('timed out','timeout','connection','urlopen','network','proxy','unreachable')):
        return 'network'
    if any(s in msg for s in ('no supported javascript','javascript runtime','js runtime','challenge solving failed')):
        return 'runtime'
    if 'live' in msg and any(s in msg for s in ('filter','premiere','upcoming','not live')):
        return 'live'
    if any(s in msg for s in ('requested format is not available','no video formats found','no suitable formats')):
        return 'format'
    if any(s in msg for s in ('postprocessing:','error merging formats','unable to merge')):
        return 'merge'
    if 'unavailable' in msg or 'private video' in msg or 'not available' in msg:
        return 'unavailable'
    return 'other'


def _explain(site,text):
    kind=_failure(text)
    messages={
        'login':'要求登录或人机验证。选中失败行可关联已获授权的本地视频。',
        'protected':'此视频需要付费或受保护，无法公开导入。',
        'region':'当前地区无法访问这个视频。',
        'unavailable':'视频已失效或无法公开访问，请核对链接。',
        'format':'没有可用的媒体格式。可关联已获授权的本地视频。',
        'network':'网络连接中断或超时，请检查网络和代理设置后重试。',
        'tls':'TLS 安全连接失败，请检查网络、系统时间和证书。',
        'dns':'域名解析失败，请检查网络与 DNS 设置。',
        'runtime':'视频解析组件不可用，请检查 yt-dlp 和 Deno 版本。',
        'live':'只支持已发布的普通视频，不处理直播或待播视频。',
        'merge':'音视频合并失败。请检查磁盘空间及 FFmpeg 组件。',
        '403':'服务器拒绝传输（HTTP 403）。请确认访问权限，或关联已获授权的本地视频。',
        '429':'请求过于频繁（HTTP 429），请稍后重试。',
        '401':'需要登录授权（HTTP 401），可关联本地视频。',
        '404':'没有找到视频（HTTP 404），请核对链接。',
        '410':'视频已下架（HTTP 410），请核对链接。',
        '412':'限制了本次访问（HTTP 412），请稍后重试。'
    }
    if kind.isdigit() and kind.startswith('5'):
        return f'{site} 服务暂时不可用（HTTP {kind}），请稍后重试。'
    # Never include raw downloader errors: these can contain temporary signed
    # stream URLs, profile paths, proxy credentials or titles.
    return site+' '+messages.get(kind,'导入失败。请检查视频是否公开可用，或关联本地视频。')


def _watch_idle(proc,finished,active,expired):
    # A socket timeout cannot bound a stalled extractor or JS process.
    while not finished.wait(5):
        if time.monotonic()-active[0]>180 and proc.poll() is None:
            expired.set()
            try:proc.kill()
            except OSError:pass
            return


def _transfer(link,temp,emit,*,audio_only,combined=False):
    title=link.name
    recent=deque(maxlen=20)
    last_error=''
    access_error=''
    stamp=0
    env=dict(os.environ,DENO_NO_UPDATE_CHECK='1',DENO_NO_PROMPT='1',
             DENO_DIR=str(DATA/'cache/deno'))
    cmd=_command(link,audio_only=audio_only,combined=combined)
    with subprocess.Popen(cmd,cwd=temp,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT,creationflags=NO_WINDOW,
                          env=env,text=True,encoding='utf8',errors='replace') as proc:
        active=[time.monotonic()]
        finished,expired=Event(),Event()
        watchdog=Thread(target=_watch_idle,args=(proc,finished,active,expired),daemon=True)
        watchdog.start()
        try:
            for line in proc.stdout:
                active[0]=time.monotonic()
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
                    if active[0]-stamp>.8:
                        fields=line[9:].split('|',2)
                        part='音轨' if fields[0]=='none' else '画面' if fields[1:2]==['none'] else '视频'
                        emit(f'{link.site} · 下载{part} {fields[-1][:40]}')
                        stamp=active[0]
                elif line:
                    recent.append(line[:2048])
                    if line.lower().startswith('error:'):
                        last_error=line[:2048]
                    # A later format error must not hide an earlier refusal,
                    # even when the bounded diagnostic history has rolled over.
                    if not access_error and _failure(recent[-1]) in (
                            'login','protected','region','401','403','404','410','412','429'):
                        access_error=recent[-1]
            code=proc.wait()
        finally:
            finished.set()
            watchdog.join(timeout=1)
    if expired.is_set():
        raise RuntimeError(_explain(link.site,'connection timed out'))
    file=temp/'source.mkv'
    if not code and file.is_file() and not file.is_symlink() and file.stat().st_size:
        return file,title
    if last_error and last_error not in recent:
        recent.append(last_error)
    diagnostic=access_error or '\n'.join(recent)
    if (link.site=='YouTube' and not combined and _failure(diagnostic) in ('format','merge')):
        emit('当前音视频格式不可用，尝试单个包含音轨的公开格式…')
        # Isolate partial downloads. Never retry authentication or access failures.
        with TemporaryDirectory(dir=temp,prefix='single-') as folder:
            single,title=_transfer(link,Path(folder),emit,audio_only=audio_only,combined=True)
            single.replace(file)
        return file,title
    raise RuntimeError(_explain(link.site,diagnostic))


def _fetch(link,temp,emit,*,audio_only=False):
    return _transfer(link,temp,emit,audio_only=audio_only)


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
