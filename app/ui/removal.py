"""Only recycle a verified result directory in the currently selected library."""
from dataclasses import dataclass
from pathlib import Path
import re
import stat

from PySide6.QtCore import QFile

from .common import (QDialog, QVBoxLayout, INK, MUTED, label, box, row, card, button,
                     warning, load_json)
from fingering.review import save_json

_RUN = re.compile(r'\d{8}-\d{6}-[a-z0-9]+(?:-\d+)?')
_FILES = {
    'analysis': {'articulation.json','duet.mid','duet.musicxml','feedback.json','frames.csv',
                 'layout.json','musical.json','notes.json','report.json','review.json','score.npz',
                 'expression-error.log','feedback-error.log','score.mid','score.musicxml'},
    'audio': {'comparison.json'},
    'waterfall': {'scene.json','events.json','comparison.json','visual.mid','diagnostic.log'},
    'scorevideo': {'result.json','evidence.zip','score.musicxml','score.mid','score.pdf',
                   'score.mscz','musescore.log','diagnostic.log'},
    'editing': {'decisions.json'},
    'vision': {'alignment.json','calibration.json','decisions.json','diagnostic.log','differences.csv',
               'fingering.json','keyboard.jpg','localization.json','review.csv','visibility.json',
               'visual_notes.csv'},
    'feedback': {'result.json','score.mid','score.mscz','score.musicxml','score.pdf'},
    'confirmed': {'confirmed.json','fingering.mscz','fingering.musicxml','fingering.pdf',
                  'musescore.log','result.json'},
    'assisted': {'changes.json','performance_assisted.mid'},
    'revisions': {'edits.json','musescore.log','result.json','score.mid','score.mscz',
                  'score.musicxml','score.pdf'},
}
_VERSIONED = {'confirmed','assisted','revisions'}
_RESULTS = {'score.pdf','score.mid','score.mscz','score.musicxml','musescore.log','performance.mid',
            'run.json','fingering_draft.musicxml','fingering_draft.mscz','fingering_draft.pdf',
            'comparison-error.log','diagnostic.log','error.log','feedback-error.log','cloud-error.log'}


@dataclass(frozen=True)
class Target:
    folder: Path
    title: str
    date: str
    external: bool
    identity: tuple


def _is_link(path):
    info = path.lstat()
    return (stat.S_ISLNK(info.st_mode) or
            bool(getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def _check_contents(folder, meta):
    # Never follow a path from run.json to determine the deletion target.
    # A local original inside a result directory must be moved out separately.
    for name in (meta.get('source'),(meta.get('vision') or {}).get('video'),
                 (meta.get('scene') or {}).get('video')):
        if name and Path(name).is_absolute() and Path(name).resolve().is_relative_to(folder):
            raise ValueError('这份任务里有原始素材，请先将原文件移到任务目录之外。')
    pending = [folder]
    stamp = []
    while pending:
        here = pending.pop()
        for path in here.iterdir():
            if _is_link(path):
                raise ValueError('结果目录包含链接，未移动任何文件。')
            info = path.stat()
            rel = path.relative_to(folder)
            group=rel.parts[0]
            depth=len(rel.parts)
            if (group=='scorevideo' and depth>1 and rel.parts[1] in ('editing','revisions')):
                group=rel.parts[1]
                depth-=1
            if path.is_dir():
                if group not in _FILES or depth>(2 if group in _VERSIONED else 1):
                    raise ValueError('目录包含其他文件夹，请先检查并移出额外内容。')
                pending.append(path)
            elif (depth==1 and path.name not in _RESULTS or
                  depth>1 and (depth!=(3 if group in _VERSIONED else 2)
                               or path.name not in _FILES.get(group,()))):
                raise ValueError('检测到额外文件，请先移出「'+path.name+'」再删除乐谱。')
            stamp.append((str(rel), info.st_ino, info.st_size, info.st_mtime_ns))
    return tuple(sorted(stamp))


def inspect(win, path):
    folder = Path(path).absolute()
    root = win.jobs.output.absolute()
    external = folder.parent.parent != root
    if external and not any(isinstance(p,str) and Path(p)==folder for p in win.prefs.get('imports',[])):
        raise ValueError('保存位置已变更，请刷新乐谱列表。')
    if not external:
        if (not _RUN.fullmatch(folder.name) or folder.resolve(strict=True)!=folder or
                root.resolve(strict=True)!=root or any(_is_link(p) for p in (root,folder.parent,folder))):
            raise ValueError('只允许移动当前曲库中的独立制谱任务，请检查目录。')
    run = folder/'run.json'
    if not external and _is_link(run):
        raise ValueError('任务记录是链接，已停止删除。')
    meta = load_json(run)
    if (not isinstance(meta,dict) or not meta.get('score') or not (folder/'score.pdf').is_file()):
        raise ValueError('找不到对应乐谱，请刷新列表。')
    if not external and (Path(meta.get('output') or '')!=folder or
                         not (folder/'score.musicxml').is_file()):
        raise ValueError('任务记录与目录不符，已停止删除。')
    if meta.get('status')=='running':
        raise ValueError('这份乐谱仍在生成，请等待任务完成或在任务队列中取消。')
    for task in win.jobs.tasks:
        if task.state not in ('等待中','处理中'):
            continue
        paths = [task.dest, *(task.args.get(k) for k in ('src','video','local_copy','reference_midi'))]
        if any(p and Path(p).is_absolute() and Path(p).resolve().is_relative_to(folder) for p in paths):
            raise ValueError('有任务正在使用这份乐谱，请等待完成或取消相关任务。')
    page = win.review_page
    if page and page.folder in (folder,folder/'scorevideo') and page.busy_export:
        raise ValueError('正在生成修订版，请完成后再删除。')
    identity = (folder.stat().st_ino,run.stat().st_mtime_ns)
    if not external:
        identity += _check_contents(folder,meta)
    return Target(folder,str(meta.get('title') or folder.name),
                  str(meta.get('started',''))[:19].replace('T',' '),external,identity)


class RemovalDialog(QDialog):
    def __init__(self, window, target):
        super().__init__(window)
        self.setWindowTitle('移出乐谱' if target.external else '删除乐谱')
        self.setFixedWidth(464)
        layout = box(QVBoxLayout,self,22,16)
        heading = '从我的乐谱移出？' if target.external else '将这份乐谱移到回收站？'
        layout.addWidget(label(heading,20,INK,True))
        panel,body = card(15,6)
        body.addWidget(label(target.title,16,INK,True,wrap=True))
        body.addWidget(label(target.date,13,MUTED))
        path = label(str(target.folder),12,MUTED,wrap=True)
        path.setToolTip(str(target.folder))
        body.addWidget(path)
        layout.addWidget(panel)
        text = ('这是外部任务，仅移除列表记录。原目录和所有文件都将保留。' if target.external else
                '本次原稿、指法、工作稿和修订版将一起移到回收站。\n'
                '原始素材、另存的文件和其他任务都会保留。')
        layout.addWidget(label(text,14,INK,wrap=True))
        self.cancel = button('取消',self.reject)
        self.cancel.setDefault(True)
        self.confirm = button('移出列表' if target.external else '移到回收站',self.accept,'danger')
        self.confirm.setAutoDefault(False)
        layout.addLayout(row(None,self.cancel,self.confirm))
        self.cancel.setFocus()


def recycle(folder):
    if not QFile.supportsMoveToTrash():
        raise OSError('系统不支持移到回收站，已停止删除。')
    ok = QFile(folder.as_posix()).moveToTrash()
    if not ok or folder.exists():
        raise OSError('未能移到回收站，请关闭正在使用该目录的程序并检查磁盘设置。')


def remove(win,path):
    """Recheck on confirmation because other windows and workers can change a job."""
    try:
        target = inspect(win,path)
        if RemovalDialog(win,target).exec()!=QDialog.Accepted:
            return False
        if inspect(win,path)!=target:
            raise ValueError('任务内容已发生变化，请刷新后重新确认。')
        folder = target.folder
        imports = win.prefs.get('imports',[])
        kept = [x for x in imports if isinstance(x,str) and Path(x)!=folder]
        if target.external:
            # Persist first so a failed save cannot be reported as a successful removal.
            win.pref_file.parent.mkdir(parents=True, exist_ok=True)
            save_json(win.pref_file,dict(win.prefs,imports=kept))
        else:
            recycle(folder)
    except (OSError,ValueError,TypeError,AttributeError,RuntimeError) as ex:
        warning(win,ex,'未能移除乐谱')
        return False
    if kept!=imports:
        win.prefs['imports']=kept
        if not target.external:
            win.save()
    if win.detail.folder==folder:
        if win.stack.currentIndex() in (4,5):
            win.show_page(2,refresh=False)
        win.discard_view()
        win.detail.pages.release()
        win.detail.folder=win.detail.stem=win.detail.print_index=None
        win.detail.meta={}
        win.detail.versions.blockSignals(True)
        win.detail.versions.clear()
        win.detail.versions.blockSignals(False)
        win.sync_header()
    win.transport.forget_position(folder)
    for task in win.jobs.tasks:
        if task.dest==folder and task.state not in ('等待中','处理中'):
            task.dest=None
            task.state=task.phase='已移出' if target.external else '已删除'
            task.message('对应的乐谱已移出列表。' if target.external else '对应的乐谱已移到回收站。')
    from .sheet import cover
    cover.cache_clear()
    win.homepage.reload()
    win.collection.reload()
    win.queue.populate()
    win.statusBar().showMessage(('已移出列表 · ' if target.external else '已移到回收站 · ')+target.title,5500)
    return True
