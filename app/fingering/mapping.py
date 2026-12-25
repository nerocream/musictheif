"""Track DuET performance IDs through quantization, voice layout and tied splits.

DuET 0.1.0 does not serialize input_id to XML. Its writer calls gliss.notation
once for each pitched, non-grace piece, including continuations. Observe those
arguments during this job only; the original writer and its bytes stay intact.
A changed writer, missing events or any inconsistent pitch fails closed.
"""
from collections import Counter
from contextlib import contextmanager
import json
import threading
import xml.etree.ElementTree as ET

_LOCK=threading.RLock()
PC={'C':0,'D':2,'E':4,'F':5,'G':7,'A':9,'B':11}


@contextmanager
def trace_layout(*, after_quantize=None):
    from duet.readable import gliss,pipeline
    pieces=[]
    thread=threading.get_ident()
    with _LOCK:
        write=pipeline.write
        notation=gliss.notation
        quantize=pipeline.quantize
        def adjust(*args,**kwargs):
            rows=quantize(*args,**kwargs)
            if threading.get_ident()==thread:
                after_quantize(rows)
            return rows
        def observe(note,is_attack,is_last_piece):
            if threading.get_ident()==thread:
                pieces.append((note.get('i'),note.get('pitch'),bool(is_attack),note.get('t')))
            return notation(note,is_attack,is_last_piece)
        def begin_pass(*args,**kwargs):
            if threading.get_ident()==thread:
                pieces.clear()
            return write(*args,**kwargs)
        try:
            if after_quantize is not None:
                pipeline.quantize=adjust
            pipeline.write=begin_pass
            gliss.notation=observe
            yield pieces
        finally:
            if after_quantize is not None:
                pipeline.quantize=quantize
            gliss.notation=notation
            pipeline.write=write


def pitch(note):
    p=note.find('pitch')
    return (int(p.findtext('octave'))+1)*12+PC[p.findtext('step')]+int(p.findtext('alter','0'))


def continuation(note):
    return (note.find("tie[@type='stop']") is not None or
            note.find("notations/tied[@type='stop']") is not None)


def map_notes(folder,pieces,audio):
    root=ET.parse(folder/'score.musicxml').getroot()
    raw=json.loads((folder/'analysis/notes.json').read_text(encoding='utf8'))
    expected={r['input_id']:r['pitch'] for r in raw}
    if expected!={r['input_id']:r['midi'] for r in audio}:
        raise ValueError('DuET 原始编号与演奏 MIDI 不一致，停止写指法。')
    written=[]
    idx=-1
    for m in root.findall('./part/measure'):
        for note in m.findall('note'):
            idx+=1
            if note.find('pitch') is not None and note.find('grace') is None:
                written.append((m.get('number'),idx,note))
    if not pieces or len(written)!=len(pieces):
        raise ValueError('无法验证 DuET 的排版顺序，未写入指法。')
    mapping={}
    seen=Counter()
    for (bar,idx,n),(i,p,attack,t) in zip(written,pieces):
        if pitch(n)!=p or attack==continuation(n):
            raise ValueError('谱面音高或连音位置与记录不符，未写入指法。')
        if not attack or i is None:
            continue
        i=int(i)
        seen[i]+=1
        if (expected.get(i)!=p or t is None or abs(audio[i]['onset_s']-float(t))>.0001
                or n.get('print-object')=='no'):
            continue
        mapping[i]=dict(xml_index=idx,bar=bar,staff=int(n.findtext('staff','1')),
                        voice=n.findtext('voice','1'))
    return {i:info for i,info in mapping.items() if seen[i]==1}


def attach(rows,locations):
    for row in rows:
        row['score']=locations.get(row['input_id'])
        if row['score'] is None and row.get('reason')!='out_of_view':
            row.update(finger=None,reason='unmapped')
