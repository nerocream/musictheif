"""Playback of paired, explicitly written piano glissandi.

The score, its printed note IDs and the clock are never expanded. Only the
sound scheduler sees the intervening keys. A verified performance can supply
the touch, timing and route of the gesture.
"""
from bisect import bisect_left
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import json


BLACK = {1, 3, 6, 8, 10}


def _route(a, b, label):
    step = 1 if b > a else -1
    keys = list(range(a, b + step, step))
    label = label.casefold()
    if 'chrom' in label or '半音' in label:
        return keys
    color = a % 12 in BLACK
    if color != (b % 12 in BLACK):
        return keys
    return [k for k in keys if (k % 12 in BLACK) == color]


def _attacks(path, digest):
    """Read locally stored attacks once per verified performance, without torch."""
    from engine import checked
    return _load(checked(path,digest),digest)


@lru_cache(maxsize=3)
def _load(path,digest):
    import mido
    attacks = []
    seconds = 0.
    for msg in mido.MidiFile(path):
        seconds += msg.time
        if msg.type == 'note_on' and msg.velocity and msg.channel != 9:
            attacks.append((seconds, msg.note, msg.velocity))
    return attacks


def _performance(xml, notes):
    if not xml:
        return {}, []
    xml = Path(xml)
    analysis = xml.parent / 'analysis'
    try:
        from engine import checked
        plan = json.loads((analysis / 'musical.json').read_text('utf8'))
        checked(xml, plan['xml_sha256'])
        rows = json.loads((analysis / 'articulation.json').read_text('utf8'))
        times = {r['xml_index']: float(r['onset_s']) for r in rows
                 if r.get('xml_index') in notes and notes[r['xml_index']].midi == r['midi']}
        return times, _attacks(xml.parent / 'performance.mid', plan['midi_sha256'])
    except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError,
            IndexError, OverflowError, ImportError):
        return {}, []


def _recorded(a, b, times, attacks):
    """Require a continuous, directional run bounded by *both* measured notes."""
    t, u = times.get(a.uid), times.get(b.uid)
    return _route_between(a.midi,b.midi,t,u,attacks)


def _route_between(first_key,last_key,t,u,attacks):
    if t is None or u is None or not .012 < u - t < 6:
        return []
    low, high = sorted((first_key,last_key))
    hits = []
    for i in range(bisect_left(attacks, (t - .0005,)), len(attacks)):
        s, key, velocity = attacks[i]
        if s > u + .0005:
            break
        if low <= key <= high:
            hits.append((s, key, velocity))
    if (len(hits) < 3 or hits[0][1] != first_key or hits[-1][1] != last_key
            or abs(hits[0][0] - t) > .0005 or abs(hits[-1][0] - u) > .0005):
        return []
    direction = 1 if first_key < last_key else -1
    if any(not 1 <= direction * (y[1] - x[1]) <= 3 or y[0] <= x[0]
           for x, y in zip(hits, hits[1:])):
        return []
    first, last = hits[0][0], hits[-1][0]
    return [((s - first) / (last - first), key, velocity) for s, key, velocity in hits]


TAG="play/other-play[@type='shipu-measured-glissando']"


def embedded(element,first,last):
    """Only use a complete, monotone run still attached to its original endpoints."""
    text=element.findtext(TAG)
    if not text or len(text)>4096:return []
    try:
        rows=json.loads(text)
        if (not isinstance(rows,list) or not 3<=len(rows)<=88
                or rows[0][0]!=0 or rows[-1][0]!=1 or rows[0][1]!=first or rows[-1][1]!=last
                or any(type(t) not in (int,float) or not 0<=t<=1 or type(k)!=int or not 21<=k<=108
                       or type(v)!=int or not 1<=v<=127 for t,k,v in rows)):
            return []
        direction=1 if first<last else -1
        if all(1<=direction*(b[1]-a[1])<=3 and b[0]>a[0] for a,b in zip(rows,rows[1:])):
            return rows
    except (ValueError,TypeError,IndexError,KeyError,RecursionError):
        pass
    return []


def preserve(score):
    """Keep existing intermediate strikes when DuET collapsed them to one line."""
    if score.tree.find('.//glissando') is None:return {}
    from xml.etree import ElementTree as ET
    source=sorted((e['onset_s'],e['midi'],e['velocity']) for e in score.audio)
    pending,runs={},{}
    for n in score.attacks:
        for mark in n.element.findall('notations/glissando'):
            key=n.staff,n.voice,mark.get('number','1')
            if mark.get('type')=='start':
                pending[key]=n
                continue
            a=pending.pop(key,None)
            if (not a or not a.event or not n.event or mark.get('type')!='stop'
                    or a.bar is not n.bar or abs(a.quarter+a.length-n.quarter)>1e-6
                    or a.element.find('play') is not None or a.element.find('tie') is not None):
                continue
            t,u=a.event['onset_s'],n.event['onset_s']
            route=_route_between(a.pitch,n.pitch,t,u,source)
            if not route:continue
            low,high=sorted((a.pitch,n.pitch))
            if any(m.event and low<m.pitch<high and t<=m.event['onset_s']<=u
                   for m in score.attacks):continue
            times=[round(row[0]*1000) for row in route]
            if any(z<=b for b,z in zip(times,times[1:])):continue
            play=ET.SubElement(a.element,'play')
            tag=ET.SubElement(play,'other-play',type='shipu-measured-glissando')
            tag.text=json.dumps(route,separators=(',',':'))
            runs[a.uid]=route
    return runs


def _pairs(marks):
    pending = defaultdict(dict)
    for note, tone, mark in marks:
        number = mark.get('number', '1')
        pair = note.staff, note.voice
        if mark.get('type') == 'start':
            pending[number][pair] = note, tone, mark.text or ''
        elif mark.get('type') == 'stop':
            group = pending[number]
            if pair not in group:
                if len(group) != 1:
                    continue
                pair = next(iter(group))
            a, first, label = group.pop(pair)
            if tone[0] - first[0] > .01 and abs(note.midi - a.midi) > 1:
                yield a, first, note, tone, label


def realize(score, xml, marks, sounds, starts):
    """Return extra attacks and retain only the written anchors for navigation."""
    times, attacks = _performance(xml, {n.uid: n for n, _, _ in marks})
    runs = {}
    for a, first, b, last, label in _pairs(marks):
        start, end = first[0], last[0]
        if a.tied_in or b.tied_in or not 0 < end - start <= 10:
            continue
        # A staff may already contain a fully written-out or hidden realization.
        low, high = sorted((a.midi, b.midi))
        if any(not n.rest and low < n.midi < high and start < starts[n.uid] < end
               and (n.staff, n.voice) == (a.staff, a.voice)
               for items in score.by_bar[a.bar:b.bar + 1] for n in items):
            continue
        played = embedded(a.elem,a.midi,b.midi) or _recorded(a, b, times, attacks)
        measured = bool(played)
        if not played:
            keys = _route(a.midi, b.midi, label)
            played = [(j / (len(keys)-1), key,
                       round(first[3] + (last[3]-first[3]) * j / (len(keys)-1)))
                      for j, key in enumerate(keys)]
        if len(played) <= 2:
            continue
        events = [(start + u * (end - start), key, value) for u, key, value in played]
        first[1] = min(first[1], events[1][0])
        extra = []
        for (t, key, value), (stop, _, _) in zip(events[1:-1], events[2:]):
            if not any(k == key and abs(st - t) < .009 for st, _, k, _ in sounds):
                extra.append([t, stop, key, value])
        sounds.extend(extra)
        runs[a.uid] = (b.uid, measured, played)
    return runs
