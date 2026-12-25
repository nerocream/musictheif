"""Transfer only measured expression between verified, matching arrangements."""
from bisect import bisect_right
from collections import defaultdict
from copy import deepcopy
from math import isfinite
from pathlib import Path
from xml.etree import ElementTree as ET

import mido
import numpy as np

from engine import fingerprint
from scoreedit import Notation
from scorevideo.alignment import _chords, _path


def _read(source, *, releases=None):
    midi = mido.MidiFile(str(source))
    if midi.type == 2 or midi.ticks_per_beat <= 0:
        raise ValueError('需要一份使用常规拍位的演奏 MIDI。')
    seconds = 0.
    attacks, pedal = [], []
    channels = set()
    pending = {}
    for msg in midi:
        seconds += msg.time
        if getattr(msg, 'channel', 9) == 9:
            continue
        if msg.type == 'note_on' and msg.velocity:
            attacks.append((seconds, msg.note, msg.velocity))
            channels.add(msg.channel)
            if releases is not None:
                lane = msg.channel,msg.note
                pending[lane] = None if lane in pending else seconds
        elif msg.type in ('note_on','note_off') and releases is not None:
            start = pending.pop((msg.channel,msg.note),None)
            if start is not None:
                releases.append((msg.note,start,seconds))
        elif msg.type == 'control_change' and msg.control == 64:
            pedal.append((seconds, msg.channel, msg.value >= 64))
    if len(attacks) < 12 or not isfinite(seconds):
        raise ValueError('可供核对的按键太少。')
    # A piano split across two channels may report the same pedal twice.
    intervals = []
    down = None
    for when, channel, pressed in pedal:
        if channel not in channels:
            continue
        if pressed and down is None:
            down = when
        elif not pressed and down is not None:
            if when - down > .035:
                intervals.append((down, when))
            down = None
    return attacks, intervals


def _notes(doc):
    events = []
    for ctx, group in zip(doc.contexts, doc.by_bar):
        for note in group:
            if note.rest or note.tied_in or not note.visible:
                continue
            when = ctx.seconds + ctx.elapsed(note.start)
            if not note.length:
                when = max(0., when - .075)
            events.append((when, note.midi, note.uid))
    return sorted(events)


def _match(written, played, *, differences=None):
    msg = '演奏与谱面的音高或节奏不够一致，未套用力度和踏板。'
    a = _chords([(t, k) for t, k, uid in written])
    b = _chords([(t, k) for t, k, v in played])
    if len(a)*len(b) > 12_000_000:
        raise ValueError('演奏过长，未能可靠配对。')
    pairs, ambiguous = _path(a, b, None)
    if ambiguous or len(pairs) < max(9, .82 * max(len(a), len(b))):
        raise ValueError(msg)
    # Fit only a time offset and global scale. Local quantisation errors in a
    # different edition must never be introduced as pauses in the PDF score.
    x = np.array([a[i][0] for i, j in pairs])
    y = np.array([b[j][0] for i, j in pairs])
    if x[-1] - x[0] < 3:
        raise ValueError(msg)
    slope, offset = np.polyfit(x, y, 1)
    for _ in range(3):
        delta = np.abs(y - (slope*x + offset))
        slope, offset = np.polyfit(x, y, 1, w=np.minimum(1., .035/np.maximum(delta, .0001)))
    if not (.46 < slope < 2.15 and np.quantile(abs(y - (slope*x + offset)), .90) < .085):
        raise ValueError(msg)
    by_pitch = defaultdict(list)
    for i, (t, key, velocity) in enumerate(played):
        by_pitch[key].append((t, i))
    candidates = []
    for t, key, uid in written:
        predicted = slope*t + offset
        attacks = by_pitch[key]
        j = bisect_right(attacks, (predicted-.16, -1))
        while j < len(attacks) and attacks[j][0] <= predicted+.16:
            candidates.append((abs(attacks[j][0]-predicted), uid, attacks[j][1]))
            j += 1
    claimed, levels, errors, assigned = set(), {}, [], {}
    for diff, uid, j in sorted(candidates):
        if uid in levels or j in claimed:
            continue
        levels[uid] = played[j][2]
        assigned[uid] = j
        claimed.add(j)
        errors.append(diff)
    if len(levels) < .91 * max(len(written), len(played)):
        raise ValueError(msg)
    if differences is not None:
        differences['assigned'] = assigned
        differences['extra'] = [(t,k) for j,(t,k,_) in enumerate(played) if j not in claimed]
    return levels, float(slope), float(offset), round(float(np.quantile(errors, .9))*1000, 1)


def _pedals(xml, doc, intervals):
    # Offset from the start of each measure at a precision of 1/480 quarter
    # or better. Preserve every existing duration, including grace and tuplets.
    starts = [ctx.seconds for ctx in doc.contexts]
    total = starts[-1] + doc.contexts[-1].elapsed(doc.spans[-1])
    locations = defaultdict(list)
    count = 0
    for a, b in intervals:
        a, b = max(0., a), min(total, b)
        if b - a < .035:
            continue
        for seconds, kind in ((a, 'start'), (b, 'stop')):
            i = bisect_right(starts, seconds) - 1
            ctx = doc.contexts[i]
            tick, at, rate = next(pt for pt in reversed(ctx.clock) if pt[1] <= seconds - starts[i])
            pos = min(doc.spans[i], tick + (seconds - starts[i] - at)/rate)
            locations[i].append((pos, kind))
        count += 1
    if not count:
        return 0
    staff = max(n.staff for g in doc.by_bar for n in g)
    for i, measure in enumerate(xml.findall('part/measure')):
        ctx = doc.contexts[i]
        factor = max(1, (480 + ctx.divisions-1) // ctx.divisions)
        for e in measure.iter():
            if e.tag in ('duration','divisions','offset') and e.text:
                e.text = str(int(e.text)*factor)
        at = next((j for j, e in enumerate(measure) if e.tag in ('note','forward','backup')), len(measure))
        for pos, kind in locations[i]:
            d = ET.Element('direction', placement='below')
            ET.SubElement(ET.SubElement(d, 'direction-type'), 'pedal', type=kind, line='yes')
            ET.SubElement(d, 'offset', sound='yes').text = str(round(pos*factor))
            ET.SubElement(d, 'staff').text = str(staff)
            measure.insert(at, d)
            at += 1
    return count


def apply(xml, midi, *, bars=None):
    """Return a new tree. On a mismatch the caller retains the untouched PDF edition."""
    source = Path(midi).resolve()
    if source.suffix.lower() not in ('.mid', '.midi') or not source.is_file():
        raise ValueError('找不到配对的演奏 MIDI。')
    digest = fingerprint(source)
    releases = []
    played, pedal = _read(source,releases=releases)
    doc = Notation(deepcopy(xml))
    written = _notes(doc)
    delta = {}
    levels, slope, lag, error = _match(written, played, differences=delta)
    if fingerprint(source) != digest:
        raise ValueError('演奏 MIDI 在核对期间发生了变化。')
    result = deepcopy(xml)
    measured_bpm = None
    if (xml.find('.//sound[@tempo]') is None and xml.find('.//metronome') is None
            and len(levels)>=24 and error<50):
        # With a missing printed mark the reader's 120 BPM is just a clock
        # unit. Recover a single measured rate only after a close global fit.
        prior = doc.contexts[0].tempo
        bpm = round(prior/slope,3)
        if 30<=bpm<=260:
            first = result.find('part/measure')
            slot = next((i for i,item in enumerate(first) if item.tag in ('note','forward','backup')),len(first))
            direction = ET.Element('direction')
            ET.SubElement(ET.SubElement(direction,'direction-type'),'words')
            ET.SubElement(direction,'sound',tempo=str(bpm))
            first.insert(slot,direction)
            measured_bpm = bpm
            slope *= bpm/prior
            doc = Notation(deepcopy(result))
    elements = result.findall('part/measure/note')
    for uid, level in levels.items():
        elements[uid].set('dynamics', str(round(100*level/90, 4)))
    pedals = 0
    if pedal and result.find('.//pedal') is None and result.find('.//sound[@damper-pedal]') is None:
        pedals = _pedals(result, doc, [((a-lag)/slope, (b-lag)/slope) for a, b in pedal])
    from .graces import transfer
    graces = transfer(result,played,releases,delta['assigned'],slope,lag)
    from music.ending import measure
    ending = measure(result,releases,scale=slope,origin=lag)
    if bars is not None:
        starts = [slope*ctx.seconds + lag for ctx in doc.contexts]
        extra = defaultdict(list)
        for when,key in delta['extra']:
            extra[max(0,bisect_right(starts,when+.012)-1)].append(key)
        for i,(bar,group) in enumerate(zip(bars,doc.by_bar)):
            ids = [n.uid for n in group if not n.rest and not n.tied_in and n.visible]
            missing = [uid for uid in ids if uid not in levels]
            bar['audio'] = dict(start_s=round(starts[i],4), matched=len(ids)-len(missing),
                                total=len(ids), missing=missing, extra=extra[i])
            if missing or extra[i]:
                bar['issues'].append('与演奏 MIDI 有差异')
    return result, dict(status='matched', source=str(source), sha256=digest, matched=len(levels),
                        attacks=len(written), observed=len(played), pedals=pedals,
                        unmatched=len(written)-len(levels), extra=len(played)-len(levels), ending=ending,
                        lag_s=round(lag, 5), scale=round(slope, 7), p90_ms=error,
                        measured_bpm=measured_bpm, grace_events=graces)
