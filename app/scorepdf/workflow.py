"""Read local PDF scores without treating page numbers as a video clock."""
import os
import json
from pathlib import Path
import shutil
import tempfile
from xml.etree import ElementTree as ET

from engine import checked, fingerprint
from engrave import render
from fingering.review import save_json
from scorevideo.notation import decode
from scorevideo.timing import printed as read_tempo
from scorevideo.workflow import _infer, _previews
from .capture import capture
from .proof import proof


def _layout(xml, rows, bars):
    """Retain source system and page boundaries when the imported bars allow it."""
    defaults = xml.find('defaults')
    if defaults is not None and not len(defaults):
        scale = ET.SubElement(defaults, 'scaling')
        ET.SubElement(scale, 'millimeters').text = '6.35'
        ET.SubElement(scale, 'tenths').text = '40'
        page = ET.SubElement(defaults, 'page-layout')
        ET.SubElement(page, 'page-height').text = '1870.87'
        ET.SubElement(page, 'page-width').text = '1322.83'
        margins = ET.SubElement(page, 'page-margins', type='both')
        for side in ('left', 'right', 'top', 'bottom'):
            ET.SubElement(margins, side+'-margin').text = '78'
    name = xml.find('part-list/score-part/part-name')
    if name is not None:
        name.set('print-object','no')
    enc = xml.find('identification/encoding')
    if enc is not None:
        for attr in ('new-system', 'new-page'):
            ET.SubElement(enc,'supports', type='yes', element='print', attribute=attr, value='yes')
    last = None
    for measure, bar in zip(xml.findall('part/measure'),bars):
        row = rows[bar['row']]
        bar.update(page=row['page'], line=row['line'])
        if last is not None and row is not last:
            boundary = measure.find('print')
            if boundary is None:
                boundary = ET.Element('print')
                measure.insert(0,boundary)
            if last['page']!=row['page']:
                boundary.attrib.pop('new-system',None)
                boundary.set('new-page','yes')
            else:
                boundary.set('new-system','yes')
        last = row


def _read_once(source, dest, title, fingers, digest, emit):
    with tempfile.TemporaryDirectory(prefix='pdf-',dir=os.environ.get('SHIPU_JOB_TEMP')) as temp:
        work = Path(temp)
        rows, stats = capture(source, work, emit)
        if fingerprint(source)!=digest:
            raise ValueError('读取期间 PDF 发生了变化，请重新选择文件。')
        rows = _infer(work, rows, emit)
        xml, bars, notes = decode(work/'raw.musicxml', rows, title)
        _layout(xml, rows, bars)
        bpm = read_tempo(work, rows, xml)
        emit('正在对照 PDF 原谱核对延音、八度和琶音…')
        changes = proof(xml, work, rows, bars, notes)
        printed = []
        if fingers:
            from scorevideo.digits import candidates
            printed = candidates(work, rows, notes, xml)
        _previews(work, dest/'evidence.zip', rows)
    return xml,bars,notes,rows,stats,bpm,changes,printed


def _previous(source, dest, title, fingers, digest):
    """Pair a verified unmodified reading without running the optical model twice."""
    from reuse import signature,find
    key = signature(source,None,None,'pdf',title,'cpu',False,False,False,False,
                    None,None,fingers=fingers,sheet=True)
    prior = find(dest.parent.parent,key)
    if prior is None:
        return
    meta = json.loads((prior/'run.json').read_text('utf8'))
    info = meta['scorevideo']
    if (info.get('source')!='pdf' or info.get('performance') or info.get('status')!='ready'
            or info['source_sha256']!=digest or info['fingers_requested']!=fingers):
        return
    xml = ET.parse(checked(prior/'score.musicxml',info['xml_sha256'])).getroot()
    report = checked(prior/'scorevideo/result.json',info['report_sha256'])
    data = json.loads(report.read_text('utf8'))
    evidence = checked(prior/'scorevideo/evidence.zip',info['evidence_sha256'])
    result = (xml,data['bars'],data['notes'],data['rows'],info['stats'],
              info.get('printed_bpm'),data.get('corrections',[]),data['printed'])
    with tempfile.TemporaryDirectory(dir=dest) as td:
        copied = Path(td)/'evidence.zip'
        shutil.copyfile(evidence,copied)
        checked(copied,info['evidence_sha256']).rename(dest/'evidence.zip')
    return result


def recognize(source, folder, meta, emit, *, fingers=False, reference=None, reuse=True):
    dest = folder/'scorevideo'
    dest.mkdir()
    digest = fingerprint(source)
    reading = None
    if reference is not None and reuse:
        try:
            reading = _previous(source,dest,meta['title'],fingers,digest)
        except (OSError,KeyError,TypeError,ValueError,AttributeError,ET.ParseError):
            pass
    if reading:
        emit('已核验原 PDF 和已有识谱结果，直接配对演奏。')
    else:
        reading = _read_once(source,dest,meta['title'],fingers,digest,emit)
    xml,bars,notes,rows,stats,bpm,changes,printed = reading
    performance = {}
    if reference is not None:
        from .performance import apply
        emit('正在核对演奏 MIDI 与 PDF 的音高和时间…')
        try:
            xml, performance = apply(xml, reference, bars=bars)
        except (OSError, TypeError, ValueError, EOFError, IndexError, OverflowError) as exc:
            reason = str(exc) if isinstance(exc,ValueError) else ''
            if not reason or reason.isascii():
                reason = '无法读取配对的演奏 MIDI，已保留原谱。'
            performance = dict(status='skipped', reason=reason[:180])
            emit(performance['reason'])
    path = folder/'score.musicxml'
    with path.open('xb') as fp:
        ET.ElementTree(xml).write(fp, encoding='utf-8', xml_declaration=True)
    edition = render(folder, emit, include_midi=True, expected_fingers=len(printed) or None,
                     verify_pdf_source=True, playback_pedals=performance.get('pedals',0))
    if (edition['project_bars']!=len(bars) or edition['project_staves']>2
            or edition['project_staves']<max(n['staff'] for n in notes)):
        raise ValueError('MuseScore 导入后小节或谱表结构发生变化，请检查原谱。')
    for number in set(edition.get('checked_import_bars',())) | set(edition.get('readback_warnings',())):
        issue='导入后时值或声部有差异，请核对原谱'
        if issue not in bars[number-1]['issues']:
            bars[number-1]['issues'].append(issue)
    skipped = sum(bool(r.get('skip')) for r in rows)
    sha = fingerprint(path)
    info = dict(source='pdf', source_sha256=digest, primary=True, engine='homr 1.0.0',
                status='partial' if skipped or stats['skipped_pages'] else 'ready',
                xml_sha256=sha, base_sha256=sha, score=edition, stats=stats,
                evidence_sha256=fingerprint(dest/'evidence.zip'), clock_source=None,
                compared={}, skipped=skipped, issues=sum(bool(b['issues']) for b in bars),
                fingers=len(printed), fingers_requested=bool(fingers), printed_bpm=bpm, cursor_bars=0,
                performance=performance, corrections=len(changes))
    report = dict(schema=1, summary=info, bars=bars, notes=notes, rows=rows, printed=printed,
                  corrections=changes, manual_only=True)
    save_json(dest/'result.json',report)
    meta.update(scorevideo=dict(info, report_sha256=fingerprint(dest/'result.json')),
                score=edition, sheet_only=True)
    emit(f"PDF 识谱 · {len(bars)} 小节，{len(notes)} 个音符，{info['issues']} 小节待核对。")
    return info
