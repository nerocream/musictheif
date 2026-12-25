"""Round-trip the actual project, never silently publish a damaged conversion."""
from collections import Counter
from fractions import Fraction
import json
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from scoreedit import Notation


def hide_pedals(path, count):
    """Keep imported MIDI controls for playback without printing extra lines."""
    tmp = path.with_suffix('.clean')
    with ZipFile(path) as src, ZipFile(tmp,'w') as dst:
        for entry in src.infolist():
            data = src.read(entry)
            if entry.filename.endswith('.mscx'):
                tree = ET.fromstring(data)
                score = tree.find('Score')
                pedals = score.findall('.//Pedal')
                if len(pedals) != count:
                    raise ValueError('踏板标记导入不完整。')
                for node in [*pedals, score]:
                    name = 'showInvisible' if node is score else 'visible'
                    flag = node.find(name)
                    if flag is None:
                        flag = ET.SubElement(node,name)
                    flag.text = '0'
                data = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
            dst.writestr(entry, data)
    tmp.replace(path)


def _timeline(file):
    doc = Notation(ET.parse(file).getroot())
    for ctx, span, group in zip(doc.contexts, doc.spans, doc.by_bar):
        d = ctx.divisions
        events = Counter((n.staff, n.midi, Fraction(n.start,d), Fraction(n.length,d),
                          n.tied_in, n.tied_out) for n in group if not n.rest)
        yield Fraction(span,d),events


def _played(before, playback, pedals):
    """A correct printed grace or tie can still be dropped by MIDI export."""
    import mido
    expected = Counter(key for _,group in before
                       for _,key,_,_,tied,_ in group.elements() if not tied)
    played = Counter()
    down = False
    intervals = 0
    for msg in mido.MidiFile(playback):
        if getattr(msg,'channel',9)==9:
            continue
        if msg.type=='note_on' and msg.velocity:
            played[msg.note]+=1
        elif msg.type=='control_change' and msg.control==64:
            if down and msg.value<64:
                intervals+=1
            down = msg.value>=64
    return dict(written=sum(expected.values()),played=sum(played.values()),
                missing=sum((expected-played).values()), extra=sum((played-expected).values()),
                pedals=intervals,pedal_mismatch=bool(pedals and intervals!=pedals))


def export(xml, project, printout, playback, binary, logfile, pedals, *, imported=False):
    from engrave import convert, _run
    if not imported:
        convert(binary, xml, project, logfile)
    if pedals:
        hide_pedals(project,pedals)
    check = project.parent/'checked.musicxml'
    jobs = [{'in':project.resolve().as_posix(), 'out':p.resolve().as_posix()}
            for p in (check,printout,playback) if p]
    batch = project.parent/'check.json'
    batch.write_text(json.dumps(jobs,ensure_ascii=False),encoding='utf8')
    if _run(binary,['-j',batch.resolve()],logfile,'PDF project verification'):
        raise ValueError('MuseScore 无法重新打开识谱工程。')
    before,after = list(_timeline(xml)),list(_timeline(check))
    if len(before)!=len(after):
        raise ValueError('MuseScore 导入后小节数量有变化，请核对源 PDF。')
    warnings = []
    for i,((span,a),(duration,b)) in enumerate(zip(before,after),1):
        if (span,a)==(duration,b):
            continue
        # A voice convention or an incomplete measure can add padding.
        # Report every discrepancy. Reject a pitch, staff or onset change.
        def pitches(events):
            return Counter(k[:3] for k in events.elements())
        if pitches(a)!=pitches(b):
            raise ValueError(f'MuseScore 回读第 {i} 小节时发现音高、起音或谱表变化。')
        warnings.append(i)
    if not playback:
        return warnings,{}
    from .graces import calibrate
    applied = calibrate(xml,project,playback,binary,logfile)
    result = _played(before,playback,pedals)
    if applied:
        result['grace_events'] = applied
    return warnings,result
