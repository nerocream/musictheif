"""Local, time-aligned second opinion on attacks. Never copy another model's roll."""
from bisect import bisect_left, bisect_right
from collections import defaultdict, Counter
from copy import copy
import json

import numpy as np

from engine import bundle
from .matching import match, by_pitch


def shifted_pass(net, tensor):
    import torch
    # Move both the eight-second window boundary and the STFT grid.
    pad = round(net.fs * net.segmentHopSizeInSecond * .437) + net.hopSize // 2
    delayed = torch.nn.functional.pad(tensor, (0, 0, pad, 0))
    extra = net.transcribe(delayed, discardSecondHalf=False)
    result = []
    for event in extra:
        start = float(event.start) - pad / net.fs
        end = min(len(tensor) / net.fs, float(event.end) - pad / net.fs)
        if event.pitch > 0 and start >= -.035 and end - max(0, start) >= .025:
            row = copy(event)
            row.start, row.end = max(0, start), end
            result.append(row)
    return result


class Independent:
    """Basic Pitch ONNX onset and frame support, timed from individual windows."""
    def __init__(self, tensor, rate):
        import onnxruntime as ort
        from scipy.signal import resample_poly
        from math import gcd
        path = bundle('comparison') / 'nmp.onnx'
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        sess = ort.InferenceSession(str(path), options, providers=['CPUExecutionProvider'])
        sr, window, step, overlap = 22050, 43844, 256, 15
        stride = window - 2 * overlap * step
        mono = tensor.mean(dim=1).cpu().numpy()
        g = gcd(rate, sr)
        samples = resample_poly(mono, sr // g, rate // g)
        n = len(samples)
        samples = np.pad(samples, (overlap * step, window))
        peaks, frames, times = [], [], []
        for i in range(0, n, stride):
            x = samples[i:i+window].reshape(1, window, 1)
            notes, onsets = sess.run(['StatefulPartitionedCall:1', 'StatefulPartitionedCall:2'],
                                     {sess.get_inputs()[0].name: x})
            peaks.append(onsets[0, overlap:-overlap])
            frames.append(notes[0, overlap:-overlap])
            times.append((i + np.arange(len(peaks[-1])) * step) / sr)
        self.times = np.concatenate(times)
        self.peaks = np.concatenate(peaks)
        self.frames = np.concatenate(frames)

    def evidence(self, pitch, seconds):
        k = pitch - 21
        if not 0 <= k < 88:
            return {}
        a, b, c = self.times.searchsorted([seconds - .055, seconds + .064, seconds + .115])
        if b <= a:
            return {}
        j = int(self.peaks[a:b, k].argmax()) + a
        return dict(onset=round(float(self.peaks[j, k]), 4),
                    frame=round(float(self.frames[a:c, k].max()), 4),
                    delta_ms=round(1000 * (self.times[j] - seconds), 1))


def _notes(events):
    return [dict(input_id=i, midi=int(n.pitch), onset_s=float(n.start), offset_s=float(n.end),
                 velocity=int(n.velocity), visible=True)
            for i,n in enumerate(sorted((e for e in events if e.pitch > 0), key=lambda e:e.start))]


def observations(first, second, independent=None):
    main, other = _notes(first), _notes(second)
    pairs = match(main, other, limit=.055)
    linked = {a['input_id']: b for a,b,_ in pairs}
    used = {b['input_id'] for _,b,_ in pairs}
    groups = by_pitch(main)
    times = {p:[a['onset_s'] for a in rows] for p,rows in groups.items()}
    def near(p, t, window):
        xs = times.get(p, [])
        return groups[p][bisect_left(xs, t-window):bisect_right(xs, t+window)]
    rows = []
    for original, items in [(True, main), (False, other)]:
        for a in items:
            i, t, p = a['input_id'], a['onset_s'], a['midi']
            if not original and (i in used or near(p,t,.075)):
                continue
            link = linked.get(i) if original else None
            evidence = independent.evidence(p,t) if independent else {}
            support = evidence.get('onset',0) >= .4 and evidence.get('frame',0) >= .25
            octave = max(near(p-12,t,.042), key=lambda x:x['velocity'], default=None)
            low = independent.evidence(p-12,t) if independent and octave else {}
            weak_upper = (octave and not support and (
                (a['velocity'] <= .63 * octave['velocity'] and a['velocity'] < 54)
                or (abs(octave['onset_s']-t) < .026 and low.get('frame',0) > .55
                    and evidence.get('frame',1) < .30 * low['frame']
                    and evidence.get('onset',1) < .48)))
            issue = None
            if not original:
                issue = 'missed' if support else 'alternate_only'
            elif weak_upper:
                issue = 'octave'
            elif not link:
                issue = 'unstable' if not support else 'secondary_miss'
            elif abs(link['offset_s'] - a['offset_s']) > max(.12, .45*(a['offset_s']-t)):
                issue = 'release'
            row = dict(midi=p, onset_s=round(t,6), offset_s=round(a['offset_s'],6),
                       velocity=a['velocity'], primary=original, second=bool(link or not original),
                       independent=evidence, supported=support, issue=issue)
            if link:
                row.update(second_onset=round(link['onset_s'],6), second_end=round(link['offset_s'],6))
            if weak_upper:
                row['lower_velocity'] = octave['velocity']
                row['lower_frame'] = low.get('frame')
            rows.append(row)
    return sorted(rows,key=lambda r:(r['onset_s'],r['midi']))


def audit(net, tensor, events, dest, emit, *, pending=None):
    emit('错开分析窗口再次识别，核对重复音、弱音和松键…')
    second = shifted_pass(net, tensor)
    emit('使用本地 Basic Pitch 交叉检查起音和八度…')
    status = 'ready'
    try:
        independent = pending.result() if pending is not None else Independent(tensor, net.fs)
    except Exception as exc:
        independent = None
        status = type(exc).__name__
        emit('本机辅助模型不可用，保留两次 Transkun 的比对结果。')
    rows = observations(events, second, independent)
    summary = dict(primary=sum(r['primary'] for r in rows), alternate=len(second),
                   matched=sum(r['primary'] and r['second'] for r in rows),
                   comparison=status, counts=dict(Counter(r['issue'] for r in rows if r['issue'])))
    dest.mkdir(exist_ok=True)
    (dest/'comparison.json').write_text(json.dumps(dict(schema=1,summary=summary,notes=rows),
                                                ensure_ascii=False,separators=(',',':')),encoding='utf8')
    return summary
