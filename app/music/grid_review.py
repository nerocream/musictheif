"""Test alternate engravings from existing DuET predictions on timing outliers.

Never run another network, consume reference data, or change the performance
MIDI. Reject any alternative losing a previously located attack. Keep the raw
DuET export intact for inspection and fallback.
"""
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import json

import numpy as np

from fingering.mapping import trace_layout
from .tempo import perform_clock
from .timeline import Timeline


def _skip_bar(raw, onsets):
    """Remove one impossible bar-number jump from a copy of a uniform grid.

    A valid silence, a meter change or a written sustain can never trigger
    this operation. The residual interval must still be musically plausible.
    """
    lengths = raw.bar_lengths
    if (len(lengths)<3 or len(set(raw.meters))!=1 or not np.allclose(lengths,lengths[0])
            or not np.allclose(np.diff(raw.bar_starts),lengths[0])):
        return 0.
    length = float(lengths[0])
    notes = raw.notes
    if length<2 or len(notes)!=len(onsets) or np.any(notes[:,2]<=0):
        return 0.
    quarters = notes[:,1]
    order = np.argsort(quarters,kind='stable')
    q,idx = np.unique(quarters[order],return_index=True)
    jumps = []
    for j in np.flatnonzero(np.diff(q)>length):
        left,right = q[j:j+2]
        residual = right-left-length
        if j<3 or j+4>=len(q) or not .125<=residual<=2:
            continue
        before = onsets[order[idx[j]:idx[j+1]]]
        after = onsets[order[idx[j+1]:idx[j+2]]]
        dt = float(np.median(after)-np.median(before))
        if (min(after)<=max(before) or dt/(right-left)>=.10 or
                not .165<=dt/residual<=2.5):
            continue
        bar = int(np.searchsorted(raw.bar_starts,left,side='right'))
        if (not 0<bar<len(lengths) or raw.keys[bar-1]!=raw.keys[bar]
                or np.any(quarters[quarters<=left]+notes[quarters<=left,2]>right-length+1e-6)):
            continue
        jumps.append((right,bar))
    if len(jumps)!=1:
        return 0.
    right,bar=jumps[0]
    quarters[quarters>=right]-=length
    raw.bar_starts=raw.bar_starts[:-1]
    raw.bar_lengths=raw.bar_lengths[:-1]
    raw.meters=raw.meters[:-1]
    raw.keys=np.delete(raw.keys,bar)
    return length


def _errors(score,clock,ids):
    return np.abs(clock.time([score.by_id[i].quarter for i in ids])-
                  np.asarray([score.by_id[i].event['onset_s'] for i in ids]))


def _accept(old,new):
    """Paired errors on the same input IDs, with global and local regression limits."""
    if len(old)<20 or len(new)!=len(old) or not np.isfinite(new).all():
        return False
    before,after=[np.mean(np.minimum(d,.2)) for d in (old,new)]
    if (after>before*.88 or before-after<.002 or
            np.quantile(new,.9)>np.quantile(old,.9) or np.median(new)>np.median(old)+.001 or
            np.sum(new>.05)>np.sum(old>.05) or np.any(new>np.maximum(.25,old+.15))):
        return False
    for i in range(0,len(old),24):
        if np.mean(np.minimum(new[i:i+24],.2)-np.minimum(old[i:i+24],.2))>.012:
            return False
    return True


def _wide_chords(score):
    groups={}
    for n in score.attacks:
        if n.element.find('notations/arpeggiate') is None:
            groups.setdefault((n.quarter,n.staff),set()).add(n.pitch)
    return sum(len(g)>5 or max(g)-min(g)>16 for g in groups.values())


def _rephase(raw, onsets):
    """Separate attacks folded onto an earlier bar by a model window.

    This is a candidate for independent timing validation, never a change to
    the input MIDI or raw predictions. Require a backwards jump AND steady,
    locally measured pulses on both sides. Leave genuine forward gaps alone.
    """
    lengths = raw.bar_lengths
    times = np.asarray(onsets, dtype=float)
    if (len(lengths) < 4 or len(raw.notes) < 36
            or not len(lengths)==len(raw.keys)==len(raw.meters)==len(raw.bar_starts)
            or len(raw.notes) != len(times) or not np.isfinite(times).all()
            or np.any(np.diff(times) < -.001) or not np.isfinite(lengths).all() or min(lengths)<=0
            or not np.allclose(np.diff(raw.bar_starts), lengths[:-1])):
        return None
    q = raw.notes[:, 1].copy()
    if not np.isfinite(q).all():return None
    locations=np.searchsorted(raw.bar_starts,q,side='right')-1
    wraps = np.flatnonzero(np.diff(q) < -.20*lengths[locations[1:]]) + 1
    if not len(wraps) or len(wraps) > len(lengths):
        return None
    inserts = []
    singles = 0
    for i in wraps:
        # A meter change elsewhere is harmless. Do not infer a missing
        # measure across a change of meter, key or a partial pickup.
        bar=int(locations[i])
        length=float(lengths[bar])
        if (not 0<=bar<len(lengths)-1 or not 2<=length<=8
                or raw.meters[bar]!=raw.meters[bar+1] or raw.keys[bar]!=raw.keys[bar+1]
                or abs(length-lengths[bar+1])>1e-6):continue
        start, end = max(0, i-30), min(i+30, len(q))
        def compatible(j):
            b=locations[j]
            return (b>=0 and raw.meters[b]==raw.meters[bar] and raw.keys[b]==raw.keys[bar]
                    and abs(lengths[b]-length)<1e-6)
        start=next((j+1 for j in range(i-1,start-1,-1) if not compatible(j)),start)
        end=next((j for j in range(i,end) if not compatible(j)),end)
        k = i-start
        if min(k, end-i) < 12 or q[i] >= q[i-1]:
            continue
        dx, dt = np.diff(q[start:end]), np.diff(times[start:end])
        eligible = (dx >= .25) & (dt >= .045)
        if min(eligible[:k-1].sum(), eligible[k:].sum()) < 5:
            continue
        period = np.median(dt[eligible] / dx[eligible])
        if not .17 <= period <= 2:
            continue
        residual = (times[start:end]-times[i])/period - (q[start:end]-q[i])
        before, after = np.median(residual[:k]), np.median(residual[k:])
        if (abs(before + length) > .135 or
                np.quantile(abs(residual[:k]-before), .8) > .11 or
                np.quantile(abs(residual[k:]-after), .8) > .11):
            continue
        if abs(after) < .135:
            # Every subsequent attack is one bar behind the measured pulse.
            # Reuse the local meter and key only at an unambiguous boundary.
            q[i:] += length
            inserts.append(bar+1)
        elif (abs(after-before) < .135 and abs(residual[k+1]-before) < .135
              and q[i-1] <= q[i]+length <= q[i+1]):
            # A single misplaced note, followed immediately by the old phase.
            q[i] += length
            singles += 1
    if not inserts and not singles:
        return None
    raw.notes[:,1] = q
    if inserts:
        order=np.insert(np.arange(len(lengths)),inserts,np.asarray(inserts)-1)
        raw.bar_lengths = lengths[order]
        raw.bar_starts = raw.bar_starts[0]+np.r_[0.,np.cumsum(raw.bar_lengths[:-1])]
        raw.keys = raw.keys[order]
        raw.meters = [raw.meters[i] for i in order]
    return dict(separated_bars=len(inserts), isolated_attacks=singles)


def _graces(score):
    return [(n.findtext('staff'), n.findtext('pitch/step'), n.findtext('pitch/alter','0'),
             n.findtext('pitch/octave')) for n in score.tree.findall('.//note[grace]')]


def _local_accept(score,other,moves,clock,new_clock):
    """Rare errors may not budge the global quantiles. Check every changed ID."""
    ids=sorted(score.by_id)
    if (not moves or not set(ids).issubset(other.by_id)
            or any(k not in score.by_id for k in moves)
            or len(other.attacks)!=len(other.by_id)
            or _graces(other)!=_graces(score) or _wide_chords(other)>_wide_chords(score)
            or [(b.number,b.meter,b.length,b.fifths) for b in other.bars]!=
               [(b.number,b.meter,b.length,b.fifths) for b in score.bars]):
        return False
    impacted={score.by_id[i].bar.number for i in moves}
    impacted.update(other.by_id[i].bar.number for i in moves)
    for i in ids:
        n,m=score.by_id[i],other.by_id[i]
        target=moves[i].target if i in moves else n.quarter
        if (m.pitch!=n.pitch or m.staff!=n.staff or abs(m.quarter-target)>1e-5
                or (i not in moves and n.bar.number not in impacted and abs(n.length-m.length)>1e-5)):
            return False
    # Deduplication may now let through an original strike previously folded
    # onto the same key. Only accept exact, independently timed input IDs.
    extra=sorted(set(other.by_id)-set(ids))
    if extra and (len(extra)>len(moves) or np.any(_errors(other,new_clock,extra)>.07)):
        return False
    old,new=_errors(score,clock,ids),_errors(other,new_clock,ids)
    focus=np.isin(ids,list(moves))
    return bool(np.isfinite(new).all() and np.all(new[focus]<.080)
                and np.all(old[focus]-new[focus]>.080)
                and np.max(new-old)<.025
                and not np.any((old<=.16)&(new>.16))
                and np.mean(new)<np.mean(old)
                and np.quantile(new,.90)<=np.quantile(old,.90)+.001
                and np.median(new)<=np.median(old)+.0005)


def alternate(work,mid,score,clock,*,proof=None):
    """Keep the existing single DuET pass for atypical grids.

    A handful of displaced attacks can hide below the global quantiles.
    Reuse each known quantized anchor for these instead of retiming the piece.
    """
    ids=sorted(score.by_id)
    if (len(ids)<24 or clock.method=='midi' or
            not all((work/f).is_file() for f in ('frames.csv','score.npz'))):
        return None
    old=_errors(score,clock,ids)
    grace=_graces(score)
    broad=(np.quantile(old,.9)>=.065 or np.sum(old>.25)>=4 or
           len(ids)+len(grace)!=len(score.audio))
    if not broad and np.max(old)<=.15:
        return None
    from .pulse import proposals,apply_moves
    from duet.engraving import write_readable_musicxml
    from duet.midi import read_performance_midi
    from duet.score import Score
    import pandas as pd

    data=read_performance_midi(mid)
    with np.load(work/'score.npz',allow_pickle=False) as archive:
        raw=Score(archive['notes'],archive['bar_starts'],archive['bar_lengths'],
                  archive['meters'].tolist(),archive['voices'],archive['keys'])
    if not np.array_equal(data['ref_pitch'],raw.notes[:,0]):
        return None
    phase=_rephase(raw,data['ref_onset'])
    moves={}
    if not phase and np.max(old)>.15:
        moves,evidence=proposals(score,clock,proof)
        if len(moves)>max(16,len(ids)*.06):moves={}
    if not phase and not moves and (not broad or grace):
        return None
    jump=0. if phase or moves else _skip_bar(raw,data['ref_onset'])
    frames=pd.read_csv(work/'frames.csv')
    with TemporaryDirectory(dir=work,prefix='grid-') as tmp:
        file=Path(tmp)/'score.musicxml'
        options=dict(retime_outliers=not bool(phase or moves))
        if jump:
            # With a whole missing bar, small disagreements near its boundary
            # are unreliable. Keep DuET's subdivision within a fifth of a beat.
            options['model_onset_tol']=.20
        adjust=(lambda rows:apply_moves(rows,moves)) if moves else None
        with trace_layout(after_quantize=adjust) as pieces:
            write_readable_musicxml(raw,data,frames,file,
                title=score.tree.findtext('./work/work-title') or '钢琴谱',cfg=options)
        other=Timeline(file,pieces,score.audio)
        checked=Counter(n.uid for n in other.attacks)
        meters=[b.meter for b in score.bars][int(bool(jump)):]
        if phase:
            # DuET may already have unfolded some, but not all, of these bars.
            from itertools import groupby
            def sections(values):
                return [(key,len(list(group))) for key,group in groupby(values)]
            new_meters=[b.meter for b in other.bars]
            old_sections,new_sections=sections(meters),sections(new_meters)
            if (not len(meters)<=len(new_meters)<=len(meters)+phase['separated_bars']
                    or len(old_sections)!=len(new_sections)
                    or any(a!=b or n>m for (a,n),(b,m) in zip(old_sections,new_sections))
                    or any(score.by_id[i].bar.meter!=other.by_id[i].bar.meter
                           for i in set(ids)&set(other.by_id))):
                return None
            meters=new_meters
        if (None in checked or any(count!=1 for count in checked.values()) or
                not set(ids).issubset(checked) or _graces(other)!=grace or
                _wide_chords(other)>_wide_chords(score) or
                [b.meter for b in other.bars]!=meters or
                any(score.by_id[i].pitch!=other.by_id[i].pitch for i in ids)):
            return None
        new_clock,stats=perform_clock(other)
        new=_errors(other,new_clock,ids)
        if moves:
            if not _local_accept(score,other,moves,clock,new_clock):
                return None
        elif not _accept(old,new):
            return None
        report=Path(tmp)/'review.json'
        issues=json.loads(report.read_text('utf8')) if report.is_file() else {}
        info=dict(original=len(ids),retained=len(other.by_id),removed_empty_quarters=jump,
                  p90_before_ms=round(float(np.quantile(old,.9))*1000,2),
                  p90_after_ms=round(float(np.quantile(new,.9))*1000,2))
        if phase:
            info.update(phase, restored_bars=len(other.bars)-len(score.bars))
        if moves:
            info.update(moved=len(moves),bars=list(dict.fromkeys(m.bar for m in moves.values())),
                        sources=evidence['evidence'])
        return other,new_clock,stats,pieces,issues,info
