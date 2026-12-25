"""Make a separate MusicXML + MSCZ + PDF edition without changing the first draft."""
from pathlib import Path
from datetime import datetime
import xml.etree.ElementTree as ET
import unicodedata
import os
from tempfile import TemporaryDirectory

from engrave import render
from engine import fingerprint
from .mapping import continuation,pitch


def new_revision(folder,prefix):
    root=folder/prefix
    root.mkdir(exist_ok=True)
    stamp=datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    out=root/stamp
    out.mkdir()
    return out


def write_xml(src,dst,rows,labels,*,draft):
    tree=ET.parse(src)
    root=tree.getroot()
    ids={str(row['input_id']):row for row in rows}
    targets=set()
    notes=root.findall('./part/measure/note')
    if not labels:
        raise ValueError('没有可写入的指法，请先确认至少一处。')
    for key,value in labels.items():
        if value not in {h+str(d) for h in 'LR' for d in range(1,6)}:
            raise ValueError('请用 L1 至 L5 或 R1 至 R5 表示每个手指。')
        row=ids[str(key)]
        spot=row.get('score')
        if not spot:
            raise ValueError(f'第 {key} 号音符无法唯一定位。')
        idx=spot['xml_index']
        if not 0<=idx<len(notes) or idx in targets:
            raise ValueError('出现重复或越界的音符编号。')
        targets.add(idx)
        n=notes[idx]
        if (n.find('pitch') is None or n.find('grace') is not None or continuation(n)
                or n.find('.//fingering') is not None or pitch(n)!=row['midi']
                or int(n.findtext('staff','1'))!=spot['staff']
                or n.findtext('voice','1')!=spot['voice']):
            raise ValueError('目标音符已发生变化，请回到本次任务的原始乐谱。')
        marks=n.find('notations')
        if marks is None:
            marks=ET.SubElement(n,'notations')
        tech=marks.find('technical')
        if tech is None:
            tech=ET.SubElement(marks,'technical')
        position='above' if value[0]=='R' else 'below'
        ET.SubElement(tech,'fingering',placement=position).text=value[1]
    title=root.find('work/work-title')
    if title is not None:
        original=title.text or ''
        note='指法候选（未校对）' if draft else '已确认指法'
        width=sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in original+' · '+note)
        title.text=original+('\n' if width>48 or '\n' in original else ' · ')+note
    dtd=('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
         '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
         '"http://www.musicxml.org/dtds/partwise.dtd">\n')
    with dst.open('x',encoding='utf8') as f:
        f.write(dtd+ET.tostring(root,encoding='unicode'))


def edition(folder,report,labels,emit=print,*,draft=False):
    from .review import save_json
    folder=Path(folder)
    original=folder/'score.musicxml'
    if fingerprint(original)!=report['xml_sha256']:
        raise ValueError('原稿发生变化，为避免错标已停止导出。')
    stem='fingering_draft' if draft else 'fingering'
    # Never expose an empty confirmed version or a draft with only its XML.
    with TemporaryDirectory(dir=folder,prefix='finger-') as td:
        temp=Path(td)
        stage=temp if draft else new_revision(temp,'confirmed')
        files=[stem+ext for ext in ('.musicxml','.mscz','.pdf')]
        if draft and any((folder/f).exists() for f in files):
            raise FileExistsError('指法候选已经存在，未覆盖原有版本。')
        if not draft:
            save_json(stage/'confirmed.json',dict(labels=labels,xml_sha256=report['xml_sha256']))
        write_xml(original,stage/files[0],report['notes'],labels,draft=draft)
        info=render(stage,emit,stem=stem,expected_fingers=len(labels))
        if fingerprint(original)!=report['xml_sha256']:
            raise ValueError('导出期间原稿发生了变化，未保存指法版本。')
        if not draft:
            root=folder/'confirmed'
            root.mkdir(exist_ok=True)
            return stage.rename(root/stage.name),info
        # The library discovers a draft by its PDF. Move that file last.
        moved=[]
        try:
            for name in files:
                source,dest=stage/name,folder/name
                if dest.exists():raise FileExistsError('其他窗口已经生成了指法候选。')
                ident=source.stat()
                source.rename(dest)
                moved.append((source,dest,ident))
        except OSError:
            for source,dest,ident in reversed(moved):
                if dest.is_file() and os.path.samestat(dest.stat(),ident):dest.rename(source)
            raise
        return folder,info
