"""Explicitly pair a PDF score with the performance selected by the user."""
from pathlib import Path
from PySide6.QtWidgets import QFileDialog, QMenu

from engine import fingerprint
from .common import load_json


def available(folder,meta):
    return (meta.get('mode') in ('media','midi') and
            not (meta.get('sheet_only') or meta.get('visual_only')) and
            (folder/'performance.mid').is_file())


def _saved(folder):
    source = folder/'performance.mid'
    meta = load_json(folder/'run.json',{}) or {}
    if (not available(folder,meta) or source.resolve().parent!=folder.resolve()
            or meta.get('status')!='complete'
            or (meta.get('performance') or {}).get('sha256')!=fingerprint(source)):
        raise ValueError('演奏 MIDI 已变更或尚未生成，请重新选择。')
    return source


def _choose_midi(detail):
    from .library import projects,date_of
    menu = QMenu(detail)
    browse = menu.addAction('选择本地演奏 MIDI…')
    recent = {}
    for folder, header in projects(detail.win):
        if not available(folder,header):
            continue
        if not recent:
            menu.addSection('最近的演奏')
        name = header.get('title','演奏').replace('&','&&')
        if len(name)>34:
            name = name[:33]+'…'
        action = menu.addAction(name+'   ·   '+date_of(header))
        recent[action] = folder
        if len(recent)>=10:
            break
    button = detail.match_pdf
    picked = menu.exec(button.mapToGlobal(button.rect().bottomLeft()))
    menu.deleteLater()
    if picked==browse:
        file = QFileDialog.getOpenFileName(detail,'选择同一编配的演奏 MIDI','','演奏 MIDI (*.mid *.midi)')[0]
        return Path(file) if file else None
    if picked in recent:
        return _saved(recent[picked])


def choose(detail):
    if detail.meta.get('mode')=='pdf':
        pdf = Path(detail.meta.get('source') or '')
        expected = detail.sheet_info.get('source_sha256')
        if pdf.suffix.lower()!='.pdf' or not pdf.is_file() or fingerprint(pdf)!=expected:
            path = QFileDialog.getOpenFileName(detail,'原文件已移动，请重新选择相同的 PDF','','钢琴谱 PDF (*.pdf)')[0]
            if not path:
                return
            pdf = Path(path)
            if fingerprint(pdf)!=expected:
                raise ValueError('与这份乐谱的原 PDF 不一致。可从首页单独导入新文件。')
        midi = _choose_midi(detail)
        if midi:
            return pdf,midi
    else:
        path = QFileDialog.getOpenFileName(detail,'选择与本次演奏对应的原谱','','钢琴谱 PDF (*.pdf)')[0]
        if path:
            return Path(path),_saved(detail.folder)
