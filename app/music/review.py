"""Per-bar inspection. Only explicit user choices may create a changed MIDI."""
from bisect import bisect_left,bisect_right
from collections import defaultdict
import re
import numpy as np

from fingering.review import pitch_name
from fusion.matching import by_pitch

MESSAGES = {
    'displaced': ('节奏','起音偏离谱面','比较前后拍，判断是否应移动这个音。'),
    'duple': ('节奏','连音还是均分','对比三连音与十六分音符的分组。'),
    'parallel': ('乐句','重复乐句节奏有差异','检查两处是否是有意的变化。'),
    'spelling': ('调性','同音异名','核对这一处临时升降记号。'),
    'key': ('调性','调号发生变化','检查新调号的起止小节。'),
    'gliss': ('节奏','连续快速音','检查滑奏和逐个按键的区别。'),
    'roll': ('节奏','可能为琶音','检查和弦各音的先后。'),
    'voice': ('双手','声部划分','检查延续音与后续旋律的分层。'),
}


def _pedals(performance):
    seconds = 0.
    start = None
    events = []
    for m in performance:
        seconds += m.time
        if m.type!='control_change' or m.control!=64:
            continue
        if m.value>=64 and start is None:
            start = seconds
        if m.value<64 and start is not None:
            events.append((start,seconds))
            start = None
    if start is not None:
        events.append((start,seconds))
    return events


def releases(score,clock,performance):
    """Separate estimated key-up, pedal-extended sound and printed duration."""
    intervals = _pedals(performance)
    starts = [a for a,_ in intervals]
    rows = {}
    for group in by_pitch(score.audio).values():
        for i,e in enumerate(group):
            uid = e['input_id']
            note = score.by_id.get(uid)
            t = e['offset_s']
            j = bisect_right(starts,t)-1
            limit = group[i+1]['onset_s'] if i+1<len(group) else float('inf')
            held = max(t,min(limit,intervals[j][1])) if j>=0 else t
            rows[uid] = dict(input_id=uid,midi=e['midi'],velocity=e['velocity'],onset_s=round(e['onset_s'],6),
                             key_up_s=round(t,6),pedal_end_s=round(held,6))
            if note:
                rows[uid].update(bar=note.bar.number,xml_index=note.index,staff=note.staff,
                                 voice=note.voice,q=round(note.quarter,6),
                                 written_start_s=round(float(clock.time(note.quarter)),6),
                                 duration_q=round(note.length,6),
                                 error_q=round(float(clock.quarter(e['onset_s'])-note.quarter),5),
                                 written_end_s=round(float(clock.time(note.quarter+note.length)),6))
    return list(rows[k] for k in sorted(rows))


def _issue(category,title,bar,detail,*,priority=1,note=None,**extras):
    row = dict(category=category,title=title,bar=str(bar),detail=detail,priority=priority,**extras)
    if note:
        row.update(xml_index=note.index,input_id=note.uid,midi=note.pitch)
    return row


def _duet(score,data):
    for item in data.get('items',[]):
        kind = item.get('kind')
        category,title,detail = MESSAGES.get(kind,('谱面','谱面分组','检查本小节的音符、连线与节奏。'))
        bars = str(item.get('bars') or '1')
        bar = re.split('[,-]',bars)[0]
        b = next((b for b in score.bars if b.number==bar),None)
        if not b:
            continue
        q = item.get('question','')
        related = None
        note = None
        if kind=='spelling':
            choices = re.match(r'([A-G][#b]*) or ([A-G][#b]*)',q)
            if choices:
                detail = f'同一音高可写作 {choices[1]} 或 {choices[2]}，请对照旋律走向。'
        if kind=='parallel':
            near = re.search(r'rhythm of bar (\d+)',str(item.get('options')))
            if near:
                related = near[1]
                detail = f'与第 {related} 小节的音高序列相同，可对照两处节奏。'
        if kind in ('displaced','duple'):
            hint = re.search(r'(\d+\.\d+):(\d+)',str(item.get('options')))
            if hint:
                match = [n for n in b.attacks if n.event and n.pitch==int(hint[2])
                         and abs(n.event['onset_s']-float(hint[1]))<.003]
                if match:
                    note = match[0]
                    detail = pitch_name(note.pitch)+' · '+detail
        yield _issue(category,title,bar,detail,priority=2 if item.get('priority')=='high' else 1,
                     related=related,bars=bars,note=note,source=item.get('id'))


def _repeated_octaves(rows):
    """Find recurring, balanced octave pairs independently of the disputed attacks."""
    wanted = {r['midi'] for r in rows if r.get('issue')=='octave'}
    if not wanted:
        return set()
    pitches = wanted | {p-12 for p in wanted}
    stable = by_pitch(r for r in rows if r['midi'] in pitches and r.get('primary') and r.get('second'))
    found = set()
    for p in wanted:
        lower = stable.get(p-12,[])
        if not lower:
            continue
        times = [r['onset_s'] for r in lower]
        first = None
        for upper in stable.get(p,[]):
            if not upper.get('supported') or upper.get('issue')=='octave':
                continue
            t = upper['onset_s']
            low = lower[bisect_left(times,t-.035):bisect_right(times,t+.035)]
            if not low or upper['velocity'] < .70*max(v['velocity'] for v in low):
                continue
            if first is None:
                first = t
            elif t-first >= .20:  # two distinct gestures, not one split attack
                found.add(p)
                break
    return found


def _guard_octave(row,recurring):
    # A weak harmonic is often quieter than its fundamental. A balanced upper
    # attack repeated elsewhere, with a second onset observation here, is risky
    # to delete just because the rendered soundfont emphasizes that frequency.
    low = row.get('lower_velocity')
    if not low or row['midi'] not in recurring or row['velocity'] < .70*low:
        return False
    extra = row.get('independent') or {}
    return row.get('second') or (extra.get('onset',0)>=.20 and abs(extra.get('delta_ms',1000))<=40)


def _audio(score,data,clock):
    groups = by_pitch(score.audio)
    times = {p:[r['onset_s'] for r in group] for p,group in groups.items()}
    starts = [b.start for b in score.bars]
    rows = data.get('notes',[])
    recurring = _repeated_octaves(rows)
    for r in rows:
        kind = r['issue']
        if r['primary']:
            xs = times.get(r['midi'],[])
            k = bisect_left(xs,r['onset_s']-.001)
            if k>=len(xs) or abs(xs[k]-r['onset_s'])>.001:
                continue
            event = groups[r['midi']][k]
            uid = event['input_id']
            note = score.by_id.get(uid)
            if not note or kind not in ('release','octave','unstable'):
                continue
            edit = dict(kind='audio_only',onset_s=event['onset_s'],midi=r['midi'],input_id=uid)
            if kind=='release':
                diff = r['second_end']-event['offset_s']
                if abs(diff)<.18:
                    continue
                title = '松键时机有分歧'
                detail = f'两次识别的松键相差 {abs(diff):.2f} 秒，检查是否受踏板影响。'
                if diff<0 and r['second_end']>event['onset_s']+.03:
                    edit.update(kind='early_release',proposed_end=r['second_end'])
                else:
                    edit = None
            elif kind=='octave':
                title = '核对高八度'
                detail = '同时响起的低八度更清楚。请确认是双音还是泛音，原音已保留。'
                if _guard_octave(r,recurring):
                    edit['manual_only'] = True
                    detail = '这对八度多次同时出现，力度相近。回放自校会保留高音，请试听后决定是否改动。'
            else:
                title = '起音待确认'
                detail = '仅首轮识别到此音，请试听后决定是否保留。'
            yield _issue('音符',title,note.bar.number,pitch_name(note.pitch)+' · '+detail,
                         priority=2 if kind!='release' else 1,note=note,edit=edit,source=kind)
        elif kind=='missed':
            q = float(clock.quarter(r['onset_s']))
            b = score.bars[max(0,bisect_right(starts,q)-1)]
            edit = dict(kind='visual_only',midi=r['midi'],onset_s=r['onset_s'],offset_s=r['offset_s'],
                        input_id=None,velocity=r['velocity'])
            yield _issue('音符','可能有漏音',b.number,
                         f"{pitch_name(r['midi'])} · 第二次识别和辅助模型均检测到起音，请确认是否补入。",
                         priority=2,edit=edit,source=kind,midi=r['midi'])


def _hands(score,clock):
    for b in score.bars:
        positions = defaultdict(list)
        for n in b.attacks:
            positions[n.quarter,n.staff].append(n)
        found = set()
        for (q,staff),notes in sorted(positions.items()):
            pitches = sorted(n.pitch for n in notes)
            side = '上' if staff==1 else '下'
            if ((len(set(pitches))>5 or pitches[-1]-pitches[0]>16) and staff not in found
                    and not any(n.element.find('notations/arpeggiate') is not None for n in notes)):
                found.add(staff)
                yield _issue('双手','同一谱表跨度较大',b.number,
                             f'{side}谱表从 {pitch_name(pitches[0])} 到 {pitch_name(pitches[-1])}，核对分手或琶音。',
                             note=notes[0])
            other = positions.get((q,2))
            if (staff==1 and other and min(pitches)<max(n.pitch for n in other)-2 and 3 not in found):
                found.add(3)
                yield _issue('双手','左右声部交叉',b.number,'两行谱表在这一拍出现高低交叉，请检查换手。',
                             note=notes[0])
        for staff in (1,2):
            ordered = sorted((n for n in b.attacks if n.staff==staff and n.event),key=lambda n:n.quarter)
            for n in ordered:
                sustain = min(float(clock.quarter(n.event['offset_s'])),b.start+b.length)
                if (sustain>n.quarter+n.length+.85 and
                        len({a.quarter for a in ordered if n.quarter<a.quarter<sustain
                             and a.voice==n.voice and abs(a.pitch-n.pitch)>=4})>=3):
                    yield _issue('双手','长音与活动声部重叠',b.number,
                                 f'{pitch_name(n.pitch)} 的按键较长，检查是否需独立声部或延音线。',note=n)
                    break


def _rhythm(score,clock):
    for b in score.bars:
        groups = defaultdict(list)
        for n in b.attacks:
            if n.event:
                groups[n.quarter].append(n)
        deviations = []
        for q,ns in groups.items():
            t = np.median([n.event['onset_s'] for n in ns])
            diff = float(clock.quarter(t)-q)
            if abs(diff)>.16 and abs(t-clock.time(q))>.068:
                deviations.append((abs(diff),diff,ns[0]))
        if deviations:
            _,d,n = max(deviations,key=lambda a:a[0])
            word = '晚' if d>0 else '早'
            yield _issue('节奏','按键与谱面错位',b.number,
                         f'{pitch_name(n.pitch)} 比局部节拍{word} {abs(d):.2f} 个四分音符，先听前后一拍。',note=n)


def _waterfall(score,clock,issues,evidence):
    """Use independent bars to protect notes, never to delete them by absence."""
    confirmed = set(evidence.get('confirmed',()))
    existing = defaultdict(list)
    for row in issues:
        edit = row.get('edit')
        if not edit:
            continue
        if edit['kind']=='audio_only' and edit['input_id'] in confirmed:
            row.update(edit=None,priority=1,detail=row['detail']+' 瀑布流也显示这次击键，已取消删音建议。')
        elif edit['kind']=='visual_only':
            existing[edit['midi']].append(row)
    starts = [b.start for b in score.bars]
    for kind in ('additions','repeats'):
        for event in evidence.get(kind,()):
            t,p = event['onset_s'],event['midi']
            bar = score.bars[max(0,bisect_right(starts,float(clock.quarter(t)))-1)]
            detail = f"{pitch_name(p)} · 视频 {event['video_s']:.2f} 秒，"
            if kind=='repeats':
                issues.append(_issue('瀑布流','同音可能再次击键',bar.number,
                    detail+'音条再次过线，原音仍在延续。请核对是否需要拆分。',priority=2,
                    note=score.by_id.get(event['input_id']),source='waterfall',video_s=event['video_s']))
                continue
            prior = next((i for i in existing[p] if abs(i['edit']['onset_s']-t)<.065),None)
            if prior:
                prior.update(detail=prior['detail']+' 瀑布流也显示这次击键。',priority=3,
                             video_s=event['video_s'])
                continue
            edit = dict(input_id=None,kind='visual_only',midi=p,onset_s=t,offset_s=event['offset_s'],
                        velocity=72,manual_only=True)
            issues.append(_issue('瀑布流','音条提示可能漏音',bar.number,
                detail+'音条清晰，演奏原稿未见对应起音。确认后才会补入副本。',priority=2,
                edit=edit,source='waterfall',midi=p,video_s=event['video_s']))


def compile_review(score,clock,plan,duet,audio,waterfall=None,*,alerts=(),sheet=(),reattacks=()):
    issues = list(alerts)+list(_duet(score,duet))
    issues += list(_audio(score,audio,clock))
    if waterfall:
        _waterfall(score,clock,issues,waterfall)
    if sheet:
        for item in issues:
            edit=item.get('edit') or {}
            if edit.get('kind')=='audio_only' and edit.get('input_id') in sheet:
                item.update(edit=None,priority=1,
                            detail=item['detail']+' 画面谱也有该音，已取消删音建议。')
    starts = [b.start for b in score.bars]
    for e in score.audio:
        if e['input_id'] in score.by_id or e['input_id'] in reattacks:
            continue
        b = score.bars[max(0,bisect_right(starts,float(clock.quarter(e['onset_s'])))-1)]
        issues.append(_issue('音符','演奏按键未单独记谱',b.number,
                             f"{pitch_name(e['midi'])} · 演奏中有这次击键，检查重音、装饰音或滑奏合并。",
                             midi=e['midi'],input_id=e['input_id'],priority=2))
    rate = clock.bpm
    typical = float(np.median(rate))
    suspicious = set()
    for i in np.flatnonzero(rate>typical*1.70):
        k = max(0,bisect_right(starts,float(clock.q[i]))-1)
        if k not in suspicious:
            issues.append(_issue('节奏','局部节拍有跳变',score.bars[k].number,
                                 '演奏间隔比谱面短很多，请检查小节线、连音和重复音。',priority=2))
            suspicious.add(k)
    issues += list(_hands(score,clock))
    issues += list(_rhythm(score,clock))
    for k in plan['keys'][1:]:
        if any(i['bar']==k['bar'] and i['category']=='调性' for i in issues):
            continue
        issues.append(_issue('调性','调号发生变化',k['bar'],'核对转调起点和前后的临时记号。',priority=2))
    for p in plan['proposals']:
        if not p['applied']:
            issues.append(_issue('调性','临时离调或转调',p['bar'],f"第 {p['bar']} 至 {p['end']} 小节出现新的调性倾向，已保留原调号。"))
    for h in plan['holds']:
        issues.append(_issue('节奏','延长或停顿',h['bar'],f"此处多停留了约 {h['extra_s']:.2f} 秒，检查是否为句间呼吸。"))
    order = {b.number:i for i,b in enumerate(score.bars)}
    issues.sort(key=lambda i:(-i['priority'],order.get(i['bar'],0),i['category']))
    for i,row in enumerate(issues):
        row['id'] = i
        if row.get('edit'):
            row['edit']['id'] = i
    return issues
