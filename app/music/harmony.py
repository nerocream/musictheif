"""Check key signatures against sustained evidence and explicit MIDI metadata."""
from collections import Counter
from itertools import groupby
import xml.etree.ElementTree as ET
import numpy as np

from .expression import MAJOR,MINOR
from fingering.mapping import PC,pitch


def _bass(b):
    return min((n.pitch for n in b.attacks if n.quarter<b.start+1),default=None)


def _tonic(bars, fifths):
    """Major/relative-minor evidence. Avoid asserting a mode on weak evidence."""
    tonic = fifths*7%12
    hist = Counter()
    bass = Counter()
    for bar in bars:
        low = _bass(bar)
        if low is not None:
            bass[low%12] += 1
        for n in bar.attacks:
            hist[n.pitch%12] += (1+min(1,n.length)*.4)*(
                1.35 if n.quarter==bar.start else 1)
    def weight(pc):
        root = pc%12
        score = (hist[root] + .35*hist[(root+7)%12])/max(1,hist.total())
        score += .62*bass[root]/max(1,bass.total())
        if bars[-1].attacks:
            last = max(n.quarter for n in bars[-1].attacks)
            ending = [n.pitch%12 for n in bars[-1].attacks if n.quarter==last]
            score += .085*(root in ending)
        return score
    gap = weight(tonic)-weight(tonic+9)
    roots = [p%12 for p in map(_bass,bars) if p is not None]
    if len(roots)>=3:
        # A tonic opening followed by an authentic or half cadence is stronger
        # than a high count of scale degree six in a bass ostinato.
        def cadence(root):
            dominant=(root+7)%12
            strength=0.
            if roots[0]==root and roots[-1] in (root,dominant):
                strength+=.17
                if roots[-2]==(root+5)%12 and roots[-1]==dominant:
                    strength+=.11
            if roots[-2:]==[dominant,root]:
                strength+=.12
            return strength
        gap+=cadence(tonic)-cadence((tonic+9)%12)
    return ('minor' if gap<0 else 'major') if abs(gap)>.085 else None,round(abs(gap),3)


def _authored(midi,score,clock):
    events = []
    ts = 0.
    for m in midi:
        ts += m.time
        if m.type!='key_signature' or m.key not in MAJOR+MINOR:
            continue
        q = float(clock.quarter(ts))
        nearest = min(range(len(score.bars)),key=lambda i:abs(score.bars[i].start-q))
        if ts<.001 or q<0:
            nearest = 0
        elif abs(score.bars[nearest].start-q)>.42:
            # A partial-bar change needs human review rather than moving the bar line.
            continue
        mode = 'minor' if m.key in MINOR else 'major'
        fifths = (MINOR if mode=='minor' else MAJOR).index(m.key)-7
        events.append((nearest,fifths,mode))
    if not events:
        return {}
    # An isolated default key must not erase a later inferred modulation.
    result = {}
    for k,(a,f,mode) in enumerate(events):
        end = events[k+1][0] if k+1<len(events) else len(score.bars)
        for i in range(a,end):
            if len(events)==1 and score.bars[i].fifths!=f:
                break
            result[i] = f,mode
    return result


def _key_node(bar, fifths, mode, change):
    attr = bar.node.find('attributes')
    if attr is None and not change:
        return
    if attr is None:
        attr = ET.Element('attributes')
        bar.node.insert(1 if bar.node.find('print') is not None else 0,attr)
    for old in attr.findall('key'):
        attr.remove(old)
    if not change:
        if len(attr)==0:
            bar.node.remove(attr)
        return
    key = ET.Element('key')
    ET.SubElement(key,'fifths').text = str(fifths)
    if mode:
        ET.SubElement(key,'mode').text = mode
    attr.insert(1 if attr.find('divisions') is not None else 0,key)


def _respell(bar,fifths):
    # Spell diatonic notes using the new signature. Leave chromatic notes and
    # tied notes with DuET's original spelling. Sounding pitches must be unchanged.
    changes = ('FCGDAEB' if fifths>=0 else 'BEADGCF')[:abs(fifths)]
    mapping = {}
    for name,value in PC.items():
        alter = (1 if fifths>0 else -1) if name in changes else 0
        mapping[(value+alter)%12] = (name,alter)
    for n,midi,_ in bar.pitches:
        if midi%12 in mapping and n.find('tie') is None and n.find('notations/tied') is None:
            name,alter = mapping[midi%12]
            node = n.find('pitch')
            node.find('step').text = name
            old = node.find('alter')
            if old is not None:
                node.remove(old)
            if alter:
                tag = ET.Element('alter')
                tag.text = str(alter)
                node.insert(1,tag)
            node.find('octave').text = str((midi-PC[name]-alter)//12-1)
        old = n.find('accidental')
        if old is not None:
            n.remove(old)
        if pitch(n)!=midi:
            raise ValueError('重新拼写后音高发生变化。')


def tonal_plan(score,midi=None,clock=None):
    from duet.readable.keyfit import propose,guard,COST
    bars = score.bars
    original = [b.fifths for b in bars]
    evidence = [[(n.pitch,1.35 if abs(n.quarter-b.start)<.001 else 1.) for n in b.attacks] for b in bars]
    proposed,_ = propose(evidence,original,switch=6.,per_fifth=.45,model_cost=.034)
    proposed,borrowed = guard(proposed,[_bass(b) for b in bars],share=.34,max_len=8)
    authors = _authored(midi,score,clock) if midi is not None else {}
    plan = original.copy()
    sources = ['duet']*len(bars)
    proposals = []
    for (old,new),ids in groupby(range(len(bars)),key=lambda j:(original[j],proposed[j])):
        ids = list(ids)
        if old==new:
            continue
        notes = [(p,w) for j in ids for p,w in evidence[j]]
        gain = sum((COST[old][p%12]-COST[new][p%12])*w for p,w in notes)
        better = sum(sum((COST[old][p%12]-COST[new][p%12])*w for p,w in evidence[j])>.6
                     for j in ids)
        apply = (len(ids)>=4 and better>=max(3,.6*len(ids)) and gain>=9
                 and gain>.09*len(notes) and not any(j in authors for j in ids))
        if apply:
            for j in ids:
                plan[j],sources[j] = new,'sustained'
        if gain>3:
            proposals.append(dict(bar=bars[ids[0]].number,end=bars[ids[-1]].number,
                                  old=old,new=new,applied=bool(apply),gain=round(float(gain),1)))
    for j,(fifths,_) in authors.items():
        plan[j],sources[j] = fifths,'midi'
    keys = []
    for (f,explicit),ids in groupby(range(len(bars)),key=lambda j:(plan[j],authors.get(j,(0,None))[1])):
        ids = list(ids)
        mode,gap = _tonic([bars[j] for j in ids],f)
        if explicit:
            mode = explicit
        j = ids[0]
        name = (MINOR if mode=='minor' else MAJOR)[f+7]
        keys.append(dict(q=bars[j].start,bar=bars[j].number,end=bars[ids[-1]].number,fifths=f,
                         name=name,mode=mode,source=sources[j],mode_margin=gap))
        for i in ids:
            b = bars[i]
            _key_node(b,f,mode,i==j)
            if b.fifths!=f:
                _respell(b,f)
                b.fifths = f
    return dict(keys=keys,proposals=proposals,
                borrowed=[dict(bar=bars[a].number,end=bars[b].number,temporary=k,kept=base)
                          for a,b,k,base in borrowed])
