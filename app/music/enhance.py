"""Reconcile the performance, DuET layout and independent review evidence."""
from collections import Counter
import json
import mido

from engine import fingerprint
from fusion.matching import performance
from .timeline import Timeline
from .tempo import perform_clock
from .harmony import tonal_plan
from .expression import annotate,expressive_midi
from .review import compile_review,releases


def _load(path):
    return json.loads(path.read_text(encoding='utf8')) if path.is_file() else {}


def _write(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False,separators=(',',':')),encoding='utf8')


def enhance(folder,pieces,authored=False,*,compare=True,optical=None):
    work = folder/'analysis'
    mid = folder/'performance.mid'
    events = performance(mid)
    midi = mido.MidiFile(mid)
    score = Timeline(work/'duet.musicxml',pieces,events)
    clock,stats = perform_clock(score,midi if authored else None,refine=compare and not authored)
    layout=pieces
    raw_review=_load(work/'review.json')
    alternative=None
    shifts={}
    reattacks={}
    audio=_load(folder/'audio/comparison.json')
    waterfall=_load(folder/'waterfall/comparison.json')
    sheet,confirmed={},set()
    if compare and not authored:
        from .pulse import refine_pulses,witnesses
        sheet,confirmed=witnesses(folder,events,optical,waterfall)
        try:
            from .grid_review import alternate
            trial=alternate(work,mid,score,clock,proof=(sheet,confirmed))
            if trial:
                score,clock,stats,layout,raw_review,alternative=trial
        except Exception as exc:
            alternative=dict(skipped=type(exc).__name__)
        from .strikes import proposals,attach
        timing=refine_pulses(score,clock)
        if timing:
            clock,stats,sections=timing
            stats['phrases']=sections
        from .ending import final_pulse
        closing=final_pulse(score,clock,audio)
        if closing:
            from .tempo import attacks,clock_stats
            stats['closing_delay_ms']=round(float(closing.time(score.bars[-1].start)
                                                  -clock.time(score.bars[-1].start))*1000,2)
            clock=closing
            stats.update(clock_stats(clock,*attacks(score)))
        shifts=proposals(score,clock,audio,closing=closing is not None)
        if audio and len(score.by_id)<len(events) and layout is pieces:
            from .reattack import restore
            try:
                retry=restore(score,clock,layout,_load(work/'notes.json'),audio)
            except (ValueError,KeyError,TypeError,IndexError,ArithmeticError,OSError):
                retry=None
            if retry and not shifts.keys() & retry[2].keys():
                score,layout,offsets,reattacks=retry
                shifts.update(offsets)
        if shifts:attach(score,shifts)
    plan = tonal_plan(score,midi if authored else None,clock)
    plan.update(annotate(score,clock))
    plan['clock'] = stats
    from .ending import measure
    ending = measure(score.tree.getroot(),[(e['midi'],e['onset_s'],e['offset_s']) for e in events],
                     origin=float(clock.seconds[0]))
    if ending:
        plan['ending']=ending
    from glissando import preserve
    runs=preserve(score)
    playback = expressive_midi(work/'duet.mid',work/'expressive.mid',midi,score,clock,plan['keys'],
                              force_layout=layout is not pieces or bool(shifts),ending=ending,runs=runs)
    score.save(work/'expressive.musicxml')
    # Reparse the resulting XML and MIDI before making either the published edition.
    checked = Timeline(work/'expressive.musicxml',layout,events)
    if [(n.pitch,n.quarter,n.staff) for n in score.attacks]!=[
            (n.pitch,n.quarter,n.staff) for n in checked.attacks]:
        raise ValueError('写入速度或调号后谱面位置发生变化。')
    rebuilt = mido.MidiFile(work/'expressive.mid')
    if sum(m.type=='note_on' and m.velocity>0 for m in rebuilt)!=playback['attacks']:
        raise ValueError('制谱 MIDI 按键总数异常。')
    release = releases(score,clock,midi)
    if reattacks:
        for uid,(index,head_id) in reattacks.items():
            # Keep the same event schema for playback, local review and
            # optional score excerpts. A printed grace takes zero beat time.
            main=score.by_id[head_id]
            start=release[uid]['onset_s']
            release[uid].update(xml_index=index,bar=main.bar.number,staff=main.staff,
                                voice=main.voice,q=round(main.quarter,6),duration_q=0.,
                                written_start_s=start,written_end_s=release[uid]['key_up_s'],
                                error_q=round(float(clock.quarter(start)-main.quarter),5))
    from .audit import verify
    try:
        timing,alerts = verify(work/'expressive.musicxml',release,clock.seconds[0])
    except (ValueError,KeyError,IndexError,ArithmeticError,OSError) as exc:
        timing,alerts = dict(status='unavailable',reason=type(exc).__name__),[]
    issues = compile_review(score,clock,plan,raw_review,audio,waterfall,alerts=alerts,
                            sheet=sheet,reattacks=reattacks)
    _write(work/'articulation.json',release)
    summary = dict(status='ready',clock=stats,playback=playback,keys=plan['keys'],
                   printed_tempos=sum(bool(p['label']) for p in plan['tempo']),
                   pickup=round(float(score.bars[0].length),5) if
                        score.bars[0].length<4*score.bars[0].meter[0]/score.bars[0].meter[1] else 0.,
                   issues=len(issues),categories=dict(Counter(i['category'] for i in issues)),
                   pedal_extended=sum(n['pedal_end_s']>n['key_up_s']+.03 for n in release))
    summary['timing_check'] = timing
    if sheet:summary['screen_matches']=len(sheet)
    if shifts:summary['measured_chord_members']=len(shifts)
    if reattacks:summary['restored_reattacks']=len(reattacks)
    if ending:
        summary['ending'] = ending
    if alternative:
        summary['grid_review']=alternative
    plan.update(schema=1,issues=issues,summary=summary,compare=audio.get('summary'),
                midi_sha256=fingerprint(mid),xml_sha256=fingerprint(work/'expressive.musicxml'),
                playback_sha256=fingerprint(work/'expressive.mid'))
    _write(work/'musical.json',plan)
    for ext in ('musicxml','mid'):
        (work/f'expressive.{ext}').replace(folder/f'score.{ext}')
    if layout is not pieces:
        pieces[:] = layout
    return summary


def save_corrections(folder,selected):
    """Re-read trusted local records. Never write to the original performance."""
    from fusion.correction import apply_changes
    from fingering.writer import new_revision
    report = _load(folder/'analysis/musical.json')
    if fingerprint(folder/'score.musicxml')!=report['xml_sha256']:
        raise ValueError('乐谱已更改，请重新制谱后再修正。')
    changes = [r['edit'] for r in report['issues'] if r.get('edit') and str(r['id']) in selected]
    data = dict(notes=performance(folder/'performance.mid'),midi_sha256=report['midi_sha256'],
                differences=changes)
    out = new_revision(folder,'assisted')
    path = out/'performance_assisted.mid'
    apply_changes(folder/'performance.mid',path,data,selected)
    _write(out/'changes.json',changes)
    return path
