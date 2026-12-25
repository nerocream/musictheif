"""Resolve exact score positions after DuET rewrites voices and splits ties."""
from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
import xml.etree.ElementTree as ET

from fingering.mapping import pitch, continuation


@dataclass
class Bar:
    number: str
    node: ET.Element
    start: float
    divisions: int
    meter: tuple
    fifths: int
    length: float = 0.
    attacks: list = field(default_factory=list)
    pitches: list = field(default_factory=list)


@dataclass
class Note:
    element: ET.Element
    bar: Bar
    quarter: float
    length: float
    pitch: int
    staff: int
    voice: str
    uid: int | None
    event: dict | None
    index: int


class Timeline:
    def __init__(self, xml, pieces, audio):
        self.tree = ET.parse(xml)
        parts = self.tree.findall('./part')
        if len(parts) != 1:
            raise ValueError('暂只支持单钢琴谱的演奏对位。')
        self.bars, self.attacks, self.by_id = [], [], {}
        self.audio = audio
        self.positions = defaultdict(list)
        cursor = Fraction()
        div, meter, fifths = 1, (4,4), 0
        layout = iter(pieces)
        ties = {}
        index = -1
        for k, elem in enumerate(parts[0].findall('measure')):
            div = int(elem.findtext('attributes/divisions',str(div)))
            sig = elem.find('attributes/time')
            if sig is not None:
                meter = (sum(map(int,sig.findtext('beats').split('+'))), int(sig.findtext('beat-type')))
            fifths = int(elem.findtext('attributes/key/fifths',str(fifths)))
            bar = Bar(elem.get('number',str(k+1)),elem,float(cursor),div,meter,fifths)
            self.bars.append(bar)
            at = last = end = cursor
            for tag in elem:
                dur = Fraction(int(tag.findtext('duration','0')),div)
                if tag.tag == 'backup':
                    at -= dur
                elif tag.tag == 'forward':
                    at += dur
                elif tag.tag == 'note':
                    index += 1
                    if tag.find('chord') is None:
                        last = at
                        at += dur
                    end = max(end,last+dur)
                    if tag.find('pitch') is None or tag.find('grace') is not None:
                        continue
                    row = next(layout,None)
                    if not row or row[1] != pitch(tag) or row[2] == continuation(tag):
                        raise ValueError('演奏与谱面音符对应关系发生变化。')
                    uid, p, attack, onset = row
                    bar.pitches.append((tag,int(p),float(last)))
                    if not attack:
                        head = ties.get((uid,int(p)))
                        if head and abs(head.quarter+head.length-float(last))<1e-6:
                            head.length += float(dur)
                        continue
                    event = None
                    if uid is not None and 0 <= int(uid) < len(audio):
                        uid = int(uid)
                        event = audio[uid]
                        if (event['midi'] != p or onset is None or
                                abs(float(onset) - event['onset_s']) > .0001):
                            event, uid = None, None
                    note = Note(tag,bar,float(last),float(dur),int(p),int(tag.findtext('staff','1')),
                                tag.findtext('voice','1'),uid,event,index)
                    ties[(uid,int(p))] = note
                    self.attacks.append(note)
                    bar.attacks.append(note)
                    if event:
                        self.positions[note.quarter].append(event)
                        self.by_id[uid] = note
                end = max(end,at)
            if end <= cursor:
                end = cursor + Fraction(4 * meter[0],meter[1])
            bar.length = float(end-cursor)
            cursor = end
        if not self.bars or next(layout,None) is not None or not self.positions:
            raise ValueError('未能建立完整的演奏时间轴。')
        self.end = float(cursor)
        self.attacks.sort(key=lambda n:(n.quarter,n.staff,n.pitch))

    def save(self, path):
        header = ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
                  '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
                  '"http://www.musicxml.org/dtds/partwise.dtd">\n')
        Path(path).write_bytes(header.encode() + ET.tostring(self.tree.getroot(), encoding='utf-8'))
