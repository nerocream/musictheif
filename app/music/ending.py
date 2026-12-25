"""Measure an existing terminal fermata without modifying any score positions."""
from copy import deepcopy
from math import isfinite
from xml.etree import ElementTree as ET
from zipfile import ZipFile


def _terminal(doc):
    notes = [n for n in doc.by_bar[-1] if not n.rest and n.length and n.visible]
    if not notes:
        return []
    start = max(n.start for n in notes)
    last = [n for n in notes if n.start==start]
    if (len(last)<2 or len({n.midi for n in last})!=len(last)
            or not any(n.elem.find('notations/fermata') is not None for n in last)
            or any(n.start+n.length!=doc.spans[-1] or n.tied_out for n in last)
            or any(n.start<start<n.start+n.length for n in notes)):
        return []
    return last


def measure(root, events, *, scale=1., origin=0.):
    """Only transfer common key-down time. Pedal and silence are not key holds."""
    if root.find('.//fermata') is None or not events:
        return
    from scoreedit import Notation
    doc = Notation(deepcopy(root))
    group = _terminal(doc)
    if not group or any('release' in n.elem.attrib for n in group):
        return
    before,_ = doc.tie_edges()
    attacks = []
    for n in group:
        v = n
        while v.tied_in:
            if v.uid not in before:
                return
            v = before[v.uid]
        ctx = doc.contexts[v.bar]
        attacks.append(ctx.seconds+ctx.elapsed(v.start))
    if max(attacks)-min(attacks)>.025:
        return
    start = max(attacks)
    ctx = doc.contexts[-1]
    end = ctx.seconds+ctx.elapsed(doc.spans[-1])
    segment = end-ctx.seconds-ctx.elapsed(group[0].start)
    if segment<.12 or ctx.clock[-1][0]>group[0].start:
        return
    last = [(key,(a-origin)/scale,(b-origin)/scale) for key,a,b in events
            if a>=origin+scale*(start-.125)]
    if (len(last)!=len(group) or {k for k,_,_ in last}!={n.midi for n in group}
            or any(not isfinite(b) or abs(a-start)>.125 or b<=a for _,a,b in last)):
        return
    # A mismatched or hanging key cannot lengthen the whole chord. Use the
    # earliest verified key-up, never a padded end-of-file timestamp.
    release = min(b for _,_,b in last)
    extra = release-end
    if extra<max(.35,.30*segment) or extra>12 or extra>30*segment:
        return
    extra_ticks = round(extra/ctx.clock[-1][2])
    if extra_ticks<1:
        return
    elapsed = extra_ticks*ctx.clock[-1][2]
    nodes = root.findall('part/measure/note')
    for n in group:
        nodes[n.uid].set('release',str(extra_ticks))
    return dict(keys=len(last),extra_s=round(elapsed,5),printed_s=round(end-start,5),
                held_s=round(end-start+elapsed,5),extra_q=extra_ticks/ctx.divisions,
                factor=round(1+extra_ticks/group[0].length,6))


def extension(doc):
    """Return the verified common terminal release encoded in MusicXML divisions."""
    notes = _terminal(doc)
    if not notes:
        return None
    try:
        ticks = {float(n.elem.get('release','0')) for n in notes}
    except ValueError:
        return None
    if len(ticks)!=1:
        return None
    extra = ticks.pop()
    factor = 1+extra/notes[0].length
    if not (1<factor<=32 and 0<extra*doc.contexts[-1].clock[-1][2]<=12.05):
        return None
    return notes,extra,factor


def _gate(doc, notes, probe):
    """Measure the saved editor's note-off margin, including tied segments."""
    import mido
    from statistics import median
    midi = mido.MidiFile(probe)
    ppq = midi.ticks_per_beat
    end = round(sum(d/c.divisions for d,c in zip(doc.spans,doc.contexts))*ppq)
    segment = round(notes[0].length*ppq/doc.contexts[-1].divisions)
    keys = {n.midi for n in notes}
    offs = {}
    t = 0
    for msg in mido.merge_tracks(midi.tracks):
        t += msg.time
        if (msg.type=='note_off' or msg.type=='note_on' and not msg.velocity) and msg.note in keys:
            offs[msg.note] = t
    if set(offs)!=keys or abs(t-end)>2 or segment<1:
        return 1.
    fractions = [1-(end-x)/segment for x in offs.values()]
    if min(fractions)<.85 or max(fractions)>1 or max(fractions)-min(fractions)>.035:
        return 1.
    return median(fractions)


def update_project(root, path, *, probe=None):
    """MuseScore imports the mark but drops note.release. Set its native stretch."""
    if (len(root.findall('part'))!=1 or root.find('.//note[@release]') is None
            or root.find('.//fermata') is None):
        return
    from scoreedit import Notation
    doc = Notation(deepcopy(root))
    result = extension(doc)
    if not result:
        return
    notes,_,factor = result
    if probe is not None:
        # Observe MIDI timing only. Never infer a gate from rendered audio,
        # and never impose a fixed gate on another editor or instrument.
        try:
            factor = min(32.,factor/_gate(doc,notes,probe()))
        except (ValueError,EOFError,RuntimeError,OSError,IndexError):
            pass
    temp = path.with_suffix('.stretch')
    with ZipFile(path) as src:
        entries = [p for p in src.namelist() if p.endswith('.mscx')]
        if len(entries)!=1:
            return
        tree = ET.fromstring(src.read(entries[0]))
        marks = []
        for staff in tree.findall('Score/Staff'):
            bars = staff.findall('Measure')
            if bars:
                marks.extend(bars[-1].findall('.//Fermata'))
        if len(marks)!=1 or len(root.findall('part/measure')[-1].findall('.//fermata'))!=1:
            return
        stretch = marks[0].find('timeStretch')
        if stretch is None:
            stretch = ET.SubElement(marks[0],'timeStretch')
        stretch.text = str(round(factor,6))
        with ZipFile(temp,'x') as dst:
            for item in src.infolist():
                data = (ET.tostring(tree, encoding='utf-8', xml_declaration=True)
                        if item.filename==entries[0] else src.read(item))
                dst.writestr(item,data)
    temp.replace(path)
    return factor
