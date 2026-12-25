"""Use a verified performance clock only inside its own optical edition.

Timing is runtime metadata. No additional speed marks are written to the score.
This module deliberately keeps the normal reader independent of OpenCV and OMR.
"""
from dataclasses import replace
import json
from math import isfinite
from pathlib import Path


def reference(bars, comparisons):
    """Reject cuts, unconfirmed repeats, weak coverage and clock discontinuities."""
    source='audio' if 'audio' in comparisons else 'waterfall'
    data=comparisons.get(source,{})
    if (not bars or data.get('status')!='aligned' or not data['total']
            or data['matched']<.82*data['total'] or data['bars']!=len(bars)):
        return
    previous=None
    for b in bars:
        if any(k in b['issues'] for k in ('跨行小节','滚动接缝缺少小节线','谱行结构存疑')):
            return
        ref=b.get(source)
        if not ref or ref['matched']<.57*ref['total']:return
        a,z=ref['start_s'],ref['end_s']
        if previous is not None and abs(a-previous)>.12:return
        if not .155*b['length']<z-a<3.1*b['length']:return
        previous=z
    return source


def _contexts(score,bars,source):
    if len(score.contexts)!=len(bars):return
    out=[]
    elapsed=0.
    for i,(b,ctx,span) in enumerate(zip(bars,score.contexts,score.spans)):
        if (str(b['number'])!=ctx.number or span<=0
                or abs(span/ctx.divisions-b['length'])>.00001):return
        ref=b[source]
        a,z=ref['start_s'],ref['end_s']
        # Adjacent rows are fit independently. Share their boundary to avoid
        # accumulating the fit residual over a long score.
        if i:a=(a+bars[i-1][source]['end_s'])/2
        if i+1<len(bars):z=(z+bars[i+1][source]['start_s'])/2
        knots=[(0,0.)]
        for q,t in ref.get('knots',[]):
            tick=round((q-b['q'])*ctx.divisions)
            if knots[-1][0]<tick<span:knots.append((tick,t-a))
        knots.append((span,z-a))
        clock=[]
        for (start,base),(end,last) in zip(knots,knots[1:]):
            scale=(last-base)/(end-start)
            if not isfinite(scale) or not .13<scale*ctx.divisions<6:return
            clock.append((start,base,scale))
        out.append(replace(ctx,seconds=elapsed,clock=clock,tempo=60/(clock[0][2]*ctx.divisions)))
        elapsed+=z-a
    return out


def for_playback(score,xml):
    """Check both files and the reference before applying any measured tempo."""
    try:
        path=Path(xml)
        if (path.name!='score.musicxml' or path.parent.name!='scorevideo'
                or getattr(score,'state',{}).get('measures')):return
        from engine import checked
        folder=path.parent.parent
        info=json.loads((folder/'run.json').read_text('utf8'))['scorevideo']
        source=info.get('clock_source')
        if source not in ('audio','waterfall') or info.get('primary'):return
        report=checked(path.parent/'result.json',info['report_sha256'])
        data=json.loads(report.read_text('utf8'))
        summary=data['summary']
        if (summary.get('clock_source')!=source or summary['skipped']
                or reference(data['bars'],summary['compared'])!=source):return
        if getattr(score,'digest',summary['xml_sha256'])!=summary['xml_sha256']:return
        checked(path,summary['xml_sha256'])
        checked(folder/'score.musicxml',summary['base_sha256'])
        media=folder/('performance.mid' if source=='audio' else 'waterfall/visual.mid')
        checked(media,summary['compared'][source]['sha256'])
        contexts=_contexts(score,data['bars'],source)
        if contexts:return source,contexts
    except (KeyError,ValueError,TypeError,AttributeError,IndexError,ArithmeticError,OSError):
        return
