"""Local-only name and payload audit. Never echo matched values or personal paths."""
import ast
from collections import Counter,defaultdict
from dataclasses import dataclass
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import unicodedata
from urllib.parse import quote
import zipfile

from stage import APP_ID,PRODUCT,ROOT,VERSION

LOCK=Path(__file__).with_name('public.lock.json')
EXE=PRODUCT+'.exe'
SCOPES=('app','runtime','models','tools','licenses','config','packaging')
ROOT_NAMES=set(SCOPES)|{'icon.ico',EXE}
SETUP=f'{PRODUCT}-{VERSION}-Windows-x64.exe'
DISTRIBUTABLE={SETUP,'SHA256.txt','发布说明.txt'}
BLOCK=4*1024**2
OVERLAP=2048
MAX_MEMBER=1024**3
DENY_DIRS={'__pycache__','.git','.svn','.idea','.vscode','.venv','.env','.codex','.build','preferences',
           'logs','output','input','diagnostics','vision_cache','tests','test','temp','tmp','downloads',
           'node_modules','gallery','recent','user_data','profiles','cookies','browser','screenshots'}
DENY_NAMES={'desktop.ini','.env','.npmrc','.netrc','_netrc','origin.json','desktop.json','responses.json',
            'run.json','fingering.json','preferences.json','secrets.json','library.path','direct_url.json',
            'uv_cache.json','uv_build.json','thumbs.db','cookies.txt','cookies.sqlite','history','auth.json',
            'credentials.json','credentials.txt','config.local.json','id_rsa','id_ed25519','record',
            'access_token','token.json','api_key','apikey.txt','known_hosts','session.json'}
DENY_EXT=set('''.bak .old .orig .tmp .tmpfile .part .cache .log .dmp .pdb .pyc .pyo .db .sqlite .sqlite3
.key .env .pfx .p12 .ppk .crash .url .lnk .user .whl .mxl .mscz .musicxml .mid .midi
.mp4 .mkv .flv .avi .mov .webm .wmv .wav .m4a .mp3 .ogg .flac .aac .srt .ass .lrc .pdf .docx
.xlsx .jpg .jpeg .webp .tif .tiff .html.bak .xlsx .tar .7z .rar .cab .iso .zip .gitignore'''.split())
# Only official runtime resources may use these formats. All are additionally
# pinned by their group fingerprints, including the built-in editor templates.
THIRD_PARTY={'tools','runtime','models','licenses'}
TOKEN_RE=re.compile(rb'(?<![0-9a-zA-Z])(?:sk-(?:proj-|svcacct-|ant-)[a-zA-Z0-9_-]{10,}|sk-[a-zA-Z0-9_-]{32,}|sk-[a-zA-Z0-9]{20,}|'
                    rb'gh[pousr]_[0-9a-zA-Z_]{30,}|github_pat_[0-9a-zA-Z_]{35,}|'
                    rb'hf_[0-9a-zA-Z]{28,}|AKIA[0-9A-Z]{16}|AIza[0-9a-zA-Z_-]{35}|'
                    rb'xox[baprs]-[0-9a-zA-Z-]{22,})')
ASSIGNED_SECRET=re.compile(rb'''(?ix)(?:authorization[ \t]*:[ \t]*bearer[ \t]+|(?:api[-_]?key|password|access_token|refresh_token|client_secret|authorization|cookie|secret_key)["']?\s*[:=]\s*["'])([a-z0-9_.+/\-=]{12,})''')
PRIVATE_KEY=re.compile(rb'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----[ \t\r\n]{0,16}[a-zA-Z0-9+/]{32,}')
PERSONAL_LINK=re.compile(rb'''(?i)(?:bilibili\.com/video/(?:bv[a-z0-9]{10}|av[0-9]{3,})|b23\.tv/[a-zA-Z0-9]{4,}|youtu\.be/[\w-]{11}|youtube\.com/watch\?v=[\w-]{11}|[?&](?:vd_source|spm_id_from|access_token|sessionid|auth_token)=\w{5,})''')
LOCAL=re.compile(rb'(?i)(?:[a-z]:[\\/]{1,3}(?:users|documents and settings)[\\/]{1,3}[^\\/<>:"\r\n\x00]{1,128}[\\/]|file:///[a-z]:/|/home/[^/ ]{1,60}/|/Users/[^/ ]{1,60}/)')
FILEPATH=re.compile(rb"""(?i)(?<![\w])(?:[a-z]:[\\/]{1,2}|\\\\[\w.-]+\\)[^'()\x00\r\n\\/*?"<>|]{1,128}[\\/]""")
EMAIL=re.compile(rb'(?i)[a-z0-9._%+-]{1,75}@[a-z0-9.-]{2,90}\.[a-z]{2,15}\b(?!\s*\()')
SECRET_HINTS=(b'sk-',b'ghp_',b'gho_',b'ghu_',b'ghs_',b'ghr_',b'github_pat_',b'AKIA',b'AIza',b'hf_',b'xox')
PRIVATE_ABS=(b'codex-clipboard-',b'.codex/',b'.codex\\',b'.codex%2f',b'vd_source=',b'spm_id_from=')


def sha256(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def is_link(path):
    info=path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT)


def safe_paths(base):
    """Never follow junctions. Include hidden entries, folders and all files."""
    if not base.is_dir() or is_link(base):raise ValueError('Invalid audit directory')
    pending=[base]
    while pending:
        folder=pending.pop()
        for path in folder.iterdir():
            if is_link(path):raise ValueError('Linked build input or redirected destination')
            if path.is_dir():pending.append(path)
            elif not path.is_file():raise ValueError('Unexpected file type')
            yield path


def _variants(value):
    if not value:return set()
    value=unicodedata.normalize('NFC',value)
    values={value,value.replace('\\','/'),value.replace('\\','\\\\')}
    raw=set()
    for s in values:
        for t in [s,s.lower(),s.upper()]:
            for enc in ('utf-8','utf-16le','utf-16be','gb18030'):
                try:raw.add(t.encode(enc))
                except UnicodeError:pass
            raw.add(quote(t,safe='').encode())
            raw.add(quote(t).encode())
            raw.add(json.dumps(t,ensure_ascii=True)[1:-1].encode())
    return raw


def identity_markers(root=ROOT):
    # Inspect only local names/identifiers. Do not load credentials or preferences.
    values={str(root)}
    for key in ('USERPROFILE','LOCALAPPDATA','APPDATA','COMPUTERNAME'):
        value=os.environ.get(key,'')
        if len(value)>=6:values.add(value)
    username=os.environ.get('USERNAME','')
    if username:
        for prefix in ('Users\\','Users/','Users\\\\','Documents and Settings\\','/home/'):
            values.add(prefix+username)
    return {marker for value in values for marker in _variants(value) if len(marker)>5}


def project_markers(root=ROOT):
    """Keep id/title fragments in memory only, with no report of their values."""
    values=set()
    for directory in ('input','output','导出','导出乐谱'):
        folder=root/directory
        if not folder.is_dir() or is_link(folder):continue
        for path in folder.iterdir():
            name=path.stem
            match=re.fullmatch(r'(?:bili|youtube|yt)-([\w-]{8,})',name,re.I)
            if match:values.add(re.sub(r'-P\d+$','',match[1]))
            elif 5<=len(name)<=135 and not re.fullmatch(r'[\d._ -]+',name):
                values.add(name)
            if directory!='output' or not path.is_dir() or is_link(path):continue
            for job in path.iterdir():
                if not job.is_dir() or is_link(job):continue
                meta=job/'run.json'
                try:
                    if not meta.is_file() or is_link(meta) or meta.stat().st_size>2**20:continue
                    data=json.loads(meta.read_text(encoding='utf-8-sig'))
                    if not isinstance(data,dict):continue
                    origin=data.get('origin',{})
                    ident=origin.get('id') if isinstance(origin,dict) else None
                    if isinstance(ident,str) and re.fullmatch(r'[\w-]{8,64}',ident):
                        values.add(ident)
                    title=data.get('title')
                    if isinstance(title,str) and 4<=len(title.strip())<=150:
                        title=title.strip()
                        if len(title)>=9 or sum(ord(c)>255 for c in title)>=4:values.add(title)
                except (OSError,ValueError,RecursionError):continue
    return {piece for v in values for piece in _variants(v) if len(piece)>6}

def _private_regex(needles):
    # Prefix sharing keeps the byte pattern small for Unicode/escaped paths.
    root={}
    for needle in needles:
        node=root
        for b in needle:node=node.setdefault(b,{})
        node[None]=None
    def emit(node):
        if None in node:return ''
        alts=[r'\x%02x'%b+emit(tail) for b,tail in node.items()]
        return alts[0] if len(alts)==1 else '(?:'+'|'.join(alts)+')'
    return emit(root).encode('ascii') if root else b''


def path_issues(relative):
    text=relative.as_posix().lower()
    parts=text.split('/')
    name=parts[-1]
    ext=relative.suffix.lower()
    if (':' in text or '\\' in text or any(p in ('','.','..') or p.endswith(('.',' ')) for p in parts)
            or any(ord(ch)<32 for ch in text)):
        yield 'unsafe name'
    if (name in DENY_NAMES or name.startswith('.env') or ext in DENY_EXT
            or any(part in DENY_DIRS or part.startswith('.') for part in parts)):
        yield 'private or temporary file'
    if ext=='.mscx' and not text.startswith('tools/mscore-dist/musescore 4/templates/'):
        yield 'score outside vendor templates'
    if ext=='.png' and not text.startswith('tools/mscore-dist/musescore 4/'):
        yield 'unexpected image'
    if ext=='.pem' and text!='runtime/lib/site-packages/certifi/cacert.pem':
        yield 'unexpected certificate'
    if ext=='.pth' and text!='models/pianolite/pianolite_joint_pianovid_r.pth':
        yield 'unexpected interpreter startup file'
    if parts[0]=='app' and len(parts)>1 and ext and ext not in {'.py','.svg'}:
        yield 'non-source application file'


def digest_id(relative):
    return hashlib.sha256(relative.as_posix().encode()).hexdigest()[:12]


def has_token(blob):
    return (any(h in blob for h in SECRET_HINTS) and TOKEN_RE.search(blob)
            or b'PRIVATE KEY' in blob and PRIVATE_KEY.search(blob))


def decoded_views(raw):
    yield raw
    if b'\x00' in raw:
        for encoding in ('utf-16le','utf-16be'):
            yield raw.decode(encoding,'ignore').encode('utf8')
    try:
        value=raw.decode('utf-8-sig')
    except UnicodeError:
        return
    if '%' in value:
        from urllib.parse import unquote
        yield unquote(value).encode()
    if '\\' in value:
        yield value.replace('\\\\','\\').encode()


def ast_values(raw):
    # Include constant concatenations and escaped Python strings. Never
    # import or execute a file being inspected.
    tree=ast.parse(raw)
    fields=[n.value.encode('utf8','replace') if isinstance(n.value,str) else n.value
            for n in ast.walk(tree) if isinstance(n,ast.Constant) and isinstance(n.value,(str,bytes))]
    return b'\n'.join(fields)


class Audit:
    def __init__(self,markers=None):
        self.markers=identity_markers()|project_markers() if markers is None else markers
        self.markers|=set(PRIVATE_ABS)
        self.private_pattern=_private_regex(self.markers)
        self.private=re.compile(self.private_pattern)
        self.problems=defaultdict(set)
        self.archive_count=self.members=self.files=self.size=0
        self.groups=defaultdict(list)

    def flag(self,relative,reason):
        self.problems[reason].add(digest_id(relative))

    def text(self,relative,raw,*,strict=True):
        for data in decoded_views(raw):
            if self.private.search(data):self.flag(relative,'local identity or project')
            if has_token(data) or ASSIGNED_SECRET.search(data):
                self.flag(relative,'credential-like value')
            if strict:
                if PERSONAL_LINK.search(data):self.flag(relative,'media identifier')
                if LOCAL.search(data):self.flag(relative,'machine-specific location')
                if b'@' in data and EMAIL.search(data):self.flag(relative,'personal contact')
                for path in FILEPATH.finditer(data):
                    if not path[0].lower().replace(b'\\',b'/').startswith((b'c:/windows/',b'c://windows/')):
                        self.flag(relative,'hard-coded path')

    def raw_scan(self,base):
        # ripgrep scans arbitrary bytes, including PE, models, icon resources,
        # installer overlays and UTF-16 strings. Private literals are sent only
        # through a local stdin pipe, never as command arguments or on disk.
        import shutil,subprocess
        rg=shutil.which('rg')
        if not rg:raise RuntimeError('ripgrep is required to verify binary resources')
        def escape(data):return b''.join(b'\\x%02x'%n for n in data)
        # "task-…" UTF-16 constants and empty PEM parser delimiters in
        # Qt are not credentials. Require a boundary and actual key material.
        narrow=rb'(?:^|[^a-zA-Z0-9])'+TOKEN_RE.pattern.removeprefix(rb'(?<![0-9a-zA-Z])')
        patterns=[self.private_pattern,narrow,PRIVATE_KEY.pattern]
        for encoding in ('utf-16-le','utf-16-be'):
            le=encoding.endswith('le')
            edge=rb'(?:^|[^a-zA-Z0-9]\x00|[^\x00])' if le else rb'(?:^|[^a-zA-Z0-9])'
            suffix=rb'(?:[A-Za-z0-9_-]\x00){24}' if le else rb'(?:\x00[A-Za-z0-9_-]){24}'
            for prefix in ('sk-','hf_','ghp_','github_pat_'):
                patterns.append(edge+escape(prefix.encode(encoding))+suffix)
        for pattern in patterns:
            if not pattern:raise RuntimeError('Empty private marker')
        # Combined fixed byte alternatives are recognized by the regex engine.
        res=subprocess.run([rg,'--no-config','--no-ignore','--hidden','--files-with-matches',
                            '--null','--text','--no-unicode','--multiline','--encoding','none',
                            '-j','2','--regex-size-limit','64M','-f','-','.'],
                           cwd=base,input=b'\n'.join(patterns),capture_output=True,timeout=600)
        if res.returncode not in (0,1) or res.stderr:
            raise RuntimeError(f'Binary audit could not complete (status {res.returncode})')
        for entry in res.stdout.split(b'\0'):
            if entry:self.flag(Path(entry.decode('utf8')),'binary identity or credential')

    def compressed(self,relative,src,limit):
        if limit>MAX_MEMBER:raise ValueError('Oversized compressed member')
        previous=b''
        while True:
            chunk=src.read(min(BLOCK,limit+1))
            if not chunk:break
            limit-=len(chunk)
            if limit<0:raise ValueError('Invalid archive size')
            block=previous+chunk
            if self.private.search(block) or has_token(block):
                self.flag(relative,'compressed identity or credential')
            previous=block[-OVERLAP:]

    def archive(self,relative,path):
        self.archive_count+=1
        if path.suffix.lower()=='.gz':
            self.members+=1
            with gzip.open(path,'rb') as src:self.compressed(relative,src,MAX_MEMBER)
            return
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist())>2*MAX_MEMBER:raise ValueError('Large archive')
            for info in z.infolist():
                self.members+=1
                if (info.flag_bits&1 or info.file_size>MAX_MEMBER or info.filename.startswith(('/','\\'))
                        or '..' in Path(info.filename).parts):
                    self.flag(relative,'uninspectable archive')
                    continue
                self.text(relative,info.filename.encode(),strict=False)
                # Stored tensor bytes are already checked by raw_scan.
                if info.compress_type!=zipfile.ZIP_STORED and not info.is_dir():
                    with z.open(info) as src:self.compressed(relative,src,info.file_size)

    def inspect(self,base,*,distribution=False):
        base=base.absolute()
        for p in safe_paths(base):
            rel=p.relative_to(base)
            top=rel.parts[0]
            if top not in (DISTRIBUTABLE if distribution else ROOT_NAMES):
                self.flag(rel,'unapproved top-level resource')
            for problem in path_issues(rel):self.flag(rel,problem)
            self.text(rel,rel.as_posix().encode(),strict=False)
            if p.is_dir():continue
            self.files+=1
            n=p.stat().st_size
            self.size+=n
            ext=p.suffix.lower()
            if ext in ('.gz','.npz','.pt','.pth','.task','.zip','.whl','.mxl','.mscz'):
                try:self.archive(rel,p)
                except (OSError,ValueError,RuntimeError,zipfile.BadZipFile,EOFError):
                    self.flag(rel,'invalid archive')
            if top not in THIRD_PARTY and ext not in ('.ico','.exe'):
                if n>4*1024**2:self.flag(rel,'oversized application resource')
                else:
                    raw=p.read_bytes()
                    self.text(rel,raw,strict=top!='packaging')
                    if ext=='.py':
                        try:self.text(rel,ast_values(raw))
                        except (ValueError,SyntaxError):self.flag(rel,'invalid application module')
            if not distribution and top!=EXE:
                self.groups[top].append((rel.as_posix(),n,sha256(p)))
        self.raw_scan(base)
        return self

    def inventory(self):
        return {k:dict(files=len(v),bytes=sum(n for _,n,_ in v),
                       sha256=hashlib.sha256(json.dumps(sorted(v),ensure_ascii=False,separators=(',',':')).encode()).hexdigest())
                for k,v in sorted(self.groups.items())}

    def finish(self):
        print(f'Checked {self.files} files, {self.size} bytes, {self.archive_count} archives / {self.members} members')
        if self.problems:
            for kind,paths in sorted(self.problems.items()):
                print(kind,len(paths),' '.join(sorted(paths)[:8]))
            raise ValueError('Release blocked. Review flagged file IDs locally.')
        print('No blocked files, private markers or credential patterns found')
