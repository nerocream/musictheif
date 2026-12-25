"""In-memory MuseScore PDF rendering and conservative piano note registration.

PDFium is used on the GUI thread only. Preview work is incremental, with no
image cache on disk and no open file handle left on the user's scores.
"""
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import xml.etree.ElementTree as ET

import pypdfium2 as pdf
from PySide6.QtGui import QImage, QPixmap


def document(path):
    doc = pdf.PdfDocument(Path(path).read_bytes())
    if not len(doc):
        doc.close()
        raise ValueError('乐谱 PDF 中没有页面。')
    return doc


def render_page(doc, number, pixels):
    page = doc[number]
    try:
        w, h = page.get_size()
        scale = min(5000 / max(w, h), pixels / w)
        bitmap = page.render(scale=scale)
        try:
            # Default opaque PDFium bitmap. Convert once into Qt-owned storage
            # while its source buffer is alive, including padded scan lines.
            if bitmap.mode=='BGR':
                pic=QImage(bitmap.buffer,bitmap.width,bitmap.height,bitmap.stride,QImage.Format_BGR888)
                return QPixmap.fromImage(pic.convertToFormat(QImage.Format_RGB32))
            pic=bitmap.to_pil().convert('RGB')
            return QPixmap.fromImage(QImage(pic.tobytes(),pic.width,pic.height,
                                            pic.width*3,QImage.Format_RGB888).copy())
        finally:
            bitmap.close()
    finally:
        page.close()


@lru_cache(maxsize=28)
def cover(path, stamp, size, identity=None):
    # stamp and length invalidate a preview when a file has been re-exported.
    doc = document(path)
    try:
        return render_page(doc, 0, 440)
    finally:
        doc.close()


def thumbnail(path):
    stat = path.stat()
    return cover(path, stat.st_mtime_ns, stat.st_size, stat.st_ino)


@dataclass(frozen=True)
class Measure:
    page: int
    left: float
    right: float
    top: float
    bass: float
    space: float

    @property
    def bottom(self):
        return self.bass + 4*self.space


def staff_segments(page, number, staves=2):
    """Each printed measure has five equal-length lines per staff."""
    groups = defaultdict(list)
    height = page.get_height()
    for obj in page.get_objects():
        if obj.type != pdf.raw.FPDF_PAGEOBJ_PATH:
            continue
        x, y, right, high = obj.get_bounds()
        if right-x > 18 and 0 < high-y < 2:
            groups[round(x,1),round(right,1)].append(height-(y+high)/2)
    result = []
    count = 5*staves
    gaps = (0,1,2,3) if staves==1 else (0,1,2,3,5,6,7,8)
    for (left,right), lines in groups.items():
        lines.sort()
        i = 0
        while i+count <= len(lines):
            block = lines[i:i+count]
            space = (block[4]-block[0])/4
            if (2 < space < 10 and (staves==1 or block[5]-block[4] > 1.5*space) and
                    all(abs(block[k+1]-block[k]-space) < .08*space for k in gaps)):
                result.append(Measure(number,left,right,block[0],block[count-5],space))
                i += count
            else:
                i += 1
    return sorted(result, key=lambda b: (round(b.top,1),b.left))


def note_heads(page):
    """Use painted glyphs, since PDFium elides repeated notes during text extraction."""
    text = page.get_textpage()
    height = page.get_height()
    silhouettes,missing = set(),[]
    try:
        for obj in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_TEXT]):
            l,b,r,t = obj.get_bounds()
            if not (2 < r-l < 16 and 2 < t-b < 12):
                continue
            obj.textpage = text
            value = obj.extract().strip()
            is_note = value in ('\ue0a2','\ue0a3','\ue0a4')
            if value and not is_note:
                continue
            signature = (obj.get_font().get_base_name(), obj.get_font_size(),
                         round(r-l,2), round(t-b,2))
            point = ((l+r)/2, height-(b+t)/2)
            if is_note:
                silhouettes.add(signature)
                yield point
            else:
                missing.append((signature,point))
        for signature,point in missing:
            if signature in silhouettes:
                yield point
    finally:
        text.close()


def music_positions(measures, bars, heads):
    """Match by printed diatonic height, then onset order within a measure.

    With ambiguous unisons, layout changes or incomplete glyphs, keep only
    the measure. An approximate pitch must never be presented as an exact hit.
    """
    from fingering.mapping import pitch
    locations = {}
    index = -1
    clefs = {1:38, 2:26}  # F5 and A3 on the top lines of treble and bass.
    for element, bar in zip(measures, bars):
        cursor = onset = 0
        groups = defaultdict(list)
        for child in element:
            if child.tag == 'attributes':
                for clef in child.findall('clef'):
                    key = (clef.findtext('sign'),clef.findtext('line'))
                    top = {('G','2'):38, ('F','4'):26}.get(key)
                    if top is not None:
                        top += 7*int(clef.findtext('clef-octave-change','0'))
                    clefs[int(clef.get('number','1'))] = top
            if child.tag in ('backup','forward'):
                cursor += (-1 if child.tag=='backup' else 1)*int(child.findtext('duration','0'))
            if child.tag != 'note':
                continue
            index += 1
            if child.find('chord') is None:
                onset = cursor
                cursor += int(child.findtext('duration','0'))
            if child.find('pitch') is None or child.get('print-object') == 'no':
                continue
            staff = int(child.findtext('staff','1'))
            top = clefs.get(staff)
            if top is None or staff not in (1,2):
                continue
            degree = int(child.findtext('pitch/octave'))*7+'CDEFGAB'.index(child.findtext('pitch/step'))
            y = (bar.top if staff == 1 else bar.bass) + (top-degree)*bar.space/2
            groups[round(y,2)].append((onset,index,pitch(child)))
        if bar.page not in heads:
            continue
        for y, notes in groups.items():
            candidates = sorted((x,cy) for x,cy in heads[bar.page]
                                if bar.left < x < bar.right and abs(cy-y) < .19*bar.space)
            if len(candidates) != len(notes) or len({n[0] for n in notes}) != len(notes):
                continue
            for (_,idx,midi),point in zip(sorted(notes),candidates):
                locations[idx] = (bar,midi,point)
    return locations


class ScoreIndex:
    def __init__(self, doc, xml, *, defer=False):
        root = ET.parse(xml).getroot()
        elements = root.findall('./part/measure')
        self.staves = 2 if (root.find("./part/measure/attributes/staves[.='2']") is not None or
                       root.find("./part/measure/note/staff[.='2']") is not None) else 1
        self.doc = doc
        self.measures = elements
        self.loaded = set()
        self.positions = {}
        self.printed = []
        self.pages = []
        self.ready = False
        if not defer:self.finish()

    def finish(self):
        while not self.ready:
            self.advance()
        return self

    def advance(self):
        """Read one page on the Qt thread. PDFium must never be used concurrently."""
        if self.ready:return
        number = len(self.pages)
        page = self.doc[number]
        try:
            self.pages.append(page.get_size())
            self.printed.extend(staff_segments(page,number,self.staves))
        finally:
            page.close()
        if len(self.pages) < len(self.doc):return
        if not self.measures or len(self.printed) != len(self.measures):
            raise ValueError('当前排版无法可靠匹配小节')
        self.bars = {m.get('number'):bar for m,bar in zip(self.measures,self.printed)}
        if len(self.bars) != len(self.measures):
            raise ValueError('小节编号重复')
        self.ready = True

    def load_page(self, number):
        # Only parse noteheads on the pages the user actually reviews.
        if number in self.loaded:
            return
        page = self.doc[number]
        try:
            heads = {number: list(note_heads(page))}
        finally:
            page.close()
        self.positions.update(music_positions(self.measures,self.printed,heads))
        self.loaded.add(number)

    def find(self, row):
        field = (row or {}).get('score') or {}
        bar = self.bars.get(str(field.get('bar')))
        if bar is None:
            return None,None
        self.load_page(bar.page)
        hit = self.positions.get(field.get('xml_index'))
        if hit and hit[:2] == (bar,row['midi']):
            return bar, hit[2]
        return bar, None

    def hit(self, page, fx, fy):
        """Return a verified print offset, or just the containing measure."""
        w,h = self.pages[page]
        x,y = fx*w,fy*h
        self.load_page(page)
        near = sorted(((px-x)**2+(py-y)**2,uid,bar) for uid,(bar,_,(px,py)) in self.positions.items()
                      if bar.page==page)
        if near and near[0][0]<36 and (len(near)==1 or near[1][0]-near[0][0]>.1):
            return near[0][1],self.printed.index(near[0][2])
        bars = [(i,bar) for i,bar in enumerate(self.printed) if bar.page==page and bar.left<=x<=bar.right
                and bar.top-4*bar.space<=y<=bar.bottom+4*bar.space]
        return None,bars[0][0] if len(bars)==1 else None
