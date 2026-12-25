"""Render MusicXML through a real MuseScore project and validate both exports."""
import os
import json
from tempfile import TemporaryDirectory
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from engine import NO_WINDOW, executable
from report_privacy import redacted

def musicxml_info(path,*,root=None):
    xml = ET.parse(path).getroot() if root is None else root
    measures = xml.findall("./part/measure")
    notes = xml.findall("./part/measure/note[pitch]")
    if not measures or not notes:
        raise ValueError("MusicXML 没有可读音符。")
    return {"bars":len(measures), "xml_notes":len(notes),
            "staves":sorted({n.findtext('staff','1') for n in notes}),
            "title":xml.findtext('./work/work-title') or xml.findtext('movement-title')}

def editor_environment():
    # MuseScore ships its own Qt. Do not leak the UI's platform plugin,
    # test display or QML import paths into the editor and its renderer.
    env=dict(os.environ)
    for key in ('QT_PLUGIN_PATH','QT_QPA_PLATFORM','QT_QPA_PLATFORM_PLUGIN_PATH',
                'QML_IMPORT_PATH','QML2_IMPORT_PATH','QT_QPA_FONTDIR'):
        env.pop(key,None)
    return env


def _run(binary,args,logfile,description):
    # Qt may leave a helper alive briefly after the converter finishes. Keep
    # both its current directory and its inherited handles out of the project.
    binary=Path(binary).resolve()
    env = dict(editor_environment(), QT_OPENGL="software", QSG_RHI_BACKEND="software")
    from editor_location import editor_location
    with editor_location(binary) as editor:
        result=subprocess.run([editor,*args],cwd=binary.parent,env=env,stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                              creationflags=NO_WINDOW,timeout=300)
    with logfile.open('ab') as log:
        log.write(("\n"+redacted(description)+"\n").encode('utf8'))
        log.write(redacted((result.stdout or b'')[-65536:].decode('utf8','replace')).encode('utf8'))
    return result.returncode

def convert(binary, src, dest, logfile):
    # Dedicated conversion for audio and compatibility fallback.
    code=_run(binary,['-o',dest.resolve(),src.resolve()],logfile,src.name+' -> '+dest.name)
    if code or not dest.is_file() or dest.stat().st_size < 100:
        raise RuntimeError(f"MuseScore 导出 {dest.suffix} 失败（{code}）。详见 {logfile}。")
    if src.suffix.lower() in ('.musicxml','.xml') and dest.suffix.lower()=='.mscz':
        from music.ending import update_project
        from music.native import write_timing
        score=ET.parse(src).getroot()
        write_timing(score,dest)
        if score.find('.//note[@release]') is not None and score.find('.//fermata') is not None:
            with TemporaryDirectory(prefix='ending-',dir=dest.parent) as td:
                def probe():
                    midi=Path(td)/'ending.mid'
                    convert(binary,dest,midi,logfile)
                    return midi
                update_project(score,dest,probe=probe)

def _export_pair(binary,xml,mscz,pdf,logfile,midi=None):
    """Ordered conversions in one process, with the MSCZ reopened for print."""
    # Some MuseScore versions do not finish audio jobs in batch mode. The
    # independent playback check therefore still renders WAV via convert().
    filepath=mscz.parent/'render.json'
    outputs=[(xml,mscz),(mscz,pdf)]
    if midi:outputs.append((mscz,midi))
    jobs=[{'in':src.resolve().as_posix(),'out':dest.resolve().as_posix()} for src,dest in outputs]
    filepath.write_text(json.dumps(jobs,ensure_ascii=False),encoding='utf8')
    description=' -> '.join([xml.name]+[p.name for _,p in outputs])+' (batch)'
    code=_run(binary,['-j',filepath.resolve()],logfile,description)
    if code or any(not p.is_file() or p.stat().st_size<100 for _,p in outputs):
        raise RuntimeError('MuseScore 批量导出失败。')


def _check_playback(midi):
    if midi is None:return
    import mido
    try:
        song=mido.MidiFile(str(midi))
    except (OSError,EOFError,ValueError,IndexError) as exc:
        raise ValueError('导出的 MIDI 不完整或无法读取。') from exc
    if not any(m.type=='note_on' and m.velocity for track in song.tracks for m in track):
        raise ValueError('导出的 MIDI 没有可播放的音符。')


def render(folder: Path, emit=print, *, stem='score', expected_fingers=None,include_midi=False,
           verify_pdf_source=False, playback_pedals=0):
    from pypdf.errors import PdfReadError
    binary=executable('musescore')
    xml=folder/(stem+'.musicxml')
    mscz=folder/(stem+'.mscz')
    pdf=folder/(stem+'.pdf')
    midi=folder/(stem+'.mid') if include_midi else None
    destinations=[mscz,pdf]+([midi] if midi else [])
    log=folder/'musescore.log'
    if any(p.exists() for p in destinations):
        raise FileExistsError('为保护现有工程，请改用空白输出目录。')
    root=ET.parse(xml).getroot()
    info=musicxml_info(xml,root=root)
    emit('MuseScore 正在生成可编辑工程并重新打开工程导出 PDF…')
    with TemporaryDirectory(prefix='print-',dir=folder) as td:
        staging=Path(td)
        project,printout=(staging/p.name for p in (mscz,pdf))
        playback=staging/midi.name if midi else None
        prepared=None
        if root.findtext('identification/encoding/software')=='homr':
            from scorevideo import printing
            prepared=printing.prepare(root,staging)
        if prepared:
            emit('正在检查谱面的声部、连音组和小节时长…')
            info['checked_import_bars']=printing.export(prepared,binary,project,printout,playback,log)
        if verify_pdf_source:
            from scorepdf.export import export
            info['readback_warnings'],info['playback_check']=export(
                xml,project,printout,playback,binary,log,playback_pedals,imported=bool(prepared))
        if prepared or verify_pdf_source:
            _check_playback(playback)
            checked=_validate(project,printout,info,expected_fingers)
        else:
            from music.native import write_timing
            check_tail=root.find('.//note[@release]') is not None and root.find('.//fermata') is not None
            def finish_project(project,sample):
                updated=write_timing(root,project)
                if check_tail:
                    from music.ending import update_project
                    updated=update_project(root,project,probe=lambda:sample) or updated
                return updated
            try:
                sample=staging/'ending.mid' if check_tail and not playback else playback
                _export_pair(binary,xml,project,printout,log,sample)
                if finish_project(project,sample) and playback:
                    convert(binary,project,playback,log)
                _check_playback(playback)
                checked=_validate(project,printout,info.copy(),expected_fingers)
            except (OSError,RuntimeError,ValueError,PdfReadError,ET.ParseError,zipfile.BadZipFile,subprocess.TimeoutExpired):
                emit('MuseScore 批量导出未通过检查，正在分步重试…')
                # A failed batch may leave an incomplete project. Stage the
                # retry separately so a later failure cannot block a retry.
                staging=staging/'retry'
                staging.mkdir()
                project,printout=staging/mscz.name,staging/pdf.name
                convert(binary,xml,project,log)
                convert(binary,project,printout,log)
                if midi:
                    sample=staging/midi.name
                    convert(binary,project,sample,log)
                    _check_playback(sample)
                checked=_validate(project,printout,info,expected_fingers)
        if any(p.exists() for p in destinations):
            raise FileExistsError('输出目录已发生变化，未覆盖现有乐谱。')
        moved=[]
        try:
            for p in destinations:
                source=staging/p.name
                identity=source.stat()
                source.rename(p)
                moved.append((p,source,identity))
        except OSError:
            for p,source,identity in reversed(moved):
                try:
                    if os.path.samestat(p.stat(),identity):p.rename(source)
                except OSError:
                    pass
            raise
        return checked


def _validate(mscz,pdf,info,expected_fingers):
    with zipfile.ZipFile(mscz) as archive:
        entry = next((s for s in archive.namelist() if s.lower().endswith('.mscx')), None)
        if not entry or archive.testzip():
            raise ValueError("MuseScore 工程校验失败。")
        doc = ET.fromstring(archive.read(entry))
        staves = doc.findall("./Score/Staff")
        if not staves or not doc.findall(".//Note"):
            raise ValueError("MuseScore 工程为空。")
        info['project_staves'] = len(staves)
        info['project_bars'] = len(staves[0].findall('Measure'))
        if expected_fingers is not None:
            count=len(doc.findall('.//Note/Fingering'))
            if count!=expected_fingers:
                raise ValueError(f'MuseScore 工程保留了 {count} / {expected_fingers} 处指法，请检查排版。')
            info['fingerings']=count
    from pypdf import PdfReader
    reader = PdfReader(str(pdf))
    # pypdf ContentStream is also a dictionary. An empty dictionary may
    # contain a full page of drawing commands, so test the stream bytes.
    if not len(reader.pages):
        raise ValueError("导出的 PDF 没有页面。")
    for page in reader.pages:
        stream = page.get_contents()
        if stream is None or not stream.get_data().strip():
            raise ValueError("PDF 含空白页或无法读取。")
    info["pdf_pages"] = len(reader.pages)
    return info
