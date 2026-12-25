"""Cross-check visual conflicts with independent local audio and pedal evidence."""
from bisect import bisect_left,bisect_right
from collections import Counter
import json

from engine import publish_file
from .matching import by_pitch


def _read(path,default):
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding='utf8'))


def _supported(row):
    """Strict contact may suppress a deletion suggestion, never create an attack."""
    c = row.get('contact') or {}
    return bool(c.get('matches_both') and c.get('votes',0)>=2
                and c.get('action') in ('added','confirmed')
                and row.get('finger') and c.get('finger')==row['finger']
                and c.get('hand')==row.get('hand'))


def attach_evidence(folder,rows,issues,visual,stats):
    events = _read(folder/'audio/comparison.json',{}).get('notes',[])
    groups = by_pitch(events)
    times = {p:[e['onset_s'] for e in group] for p,group in groups.items()}
    detail = _read(folder/'analysis/articulation.json',[])
    acoustic = {}
    for row in rows:
        i,t,p = row['input_id'],row['onset_s'],row['midi']
        if 0<=i<len(detail):
            a = detail[i]
            row['release'] = {k:a[k] for k in ('key_up_s','pedal_end_s','written_end_s') if k in a}
            if row.get('visual_id') is not None:
                v = visual[row['visual_id']]
                if v.get('release_seen'):
                    row['release']['visible_end_s'] = round((v['offset_s']-stats['shift_s'])/stats['rate'],5)
        xs = times.get(p,[])
        j = bisect_left(xs,t-.001)
        if j<len(xs) and abs(xs[j]-t)<.001 and groups[p][j]['primary']:
            e = acoustic[i] = groups[p][j]
            row['audio_check'] = dict(second=e['second'],independent=e['supported'],issue=e['issue'])
    kept = []
    vetoes = Counter()
    for r in issues:
        i,t,p = r['input_id'],r['onset_s'],r['midi']
        e = acoustic.get(i)
        priority = 1
        why = '画面和演奏记录存在差异，请先核对。'
        if r['kind']=='audio_only':
            if _supported(rows[i]):
                vetoes['contact_confirmed'] += 1
                continue
            if e and e['second'] and e['supported']:
                # Invisible attacks (hands, wrists, camera cut) are common. A missing
                # visual detection must never become evidence to drop a stable note.
                vetoes['audio_confirmed'] += 1
                continue
            if e and e['issue'] in ('octave','unstable'):
                priority = 3
                why = '画面缺少对应击键，音频复核也存在分歧。'
            elif e and (e['second'] or e['supported']):
                vetoes['no_visual_proof'] += 1
                continue
            else:
                why = '画面未检测到对应击键，可能受手部遮挡。'
        if r['kind']=='visual_only':
            xs = times.get(p,[])
            alt = [a for a in groups.get(p,[])[bisect_left(xs,t-.065):bisect_right(xs,t+.065)]
                   if not a['primary']]
            if alt:
                priority = 3
                why = '独立画面击键与第二次音频识别一致，可能有漏音。'
                r['velocity'] = alt[0]['velocity']
            else:
                why = '只有画面提示按键，需试听确认后再补音。'
        if r['kind']=='early_release':
            release = rows[i].get('release',{})
            earlier = r['proposed_end']
            if e and e.get('second_end') and abs(earlier-e['second_end'])<.08:
                priority = 3
                why = '第二轮音频与画面的松键时间接近，踏板会单独保留。'
            elif release.get('pedal_end_s',0)>release.get('key_up_s',0)+.05:
                why = '踏板仍在延音，按键和谱面时值需分别判断。'
            else:
                why = '画面显示提前松键，请检查手指离键与声音衰减。'
        r.update(priority=priority,explanation=why)
        kept.append(r)
    kept.sort(key=lambda x:(-x['priority'],x['video_s']))
    for j,e in enumerate(kept):
        e['id'] = j
    return kept,dict(vetoed=dict(vetoes),corroborated=sum(r['priority']==3 for r in kept),
                     retained=len(kept))


def _staff_issues(rows):
    """Flag sustained differences. A staff indicates a voice, not a mandatory hand."""
    groups = {}
    for r in rows:
        spot=r.get('score') or {}
        staff=spot.get('staff')
        if (staff in (1,2) and spot.get('bar') is not None and _supported(r)
                and r.get('visual_id') is not None and r.get('hand') in ('L','R')):
            groups.setdefault((spot['bar'],staff),[]).append(r)
    for (bar,staff),group in groups.items():
        side='L' if staff==1 else 'R'
        opposite=sorted((r for r in group if r['hand']==side),key=lambda r:r['onset_s'])
        # Do not turn several fingers of a single chord into multiple anchors.
        if (len(opposite)<2 or len(opposite)*3<len(group)*2
                or opposite[-1]['onset_s']-opposite[0]['onset_s']<.10):
            continue
        first=opposite[0]
        line,hand=('上','左') if staff==1 else ('下','右')
        yield dict(category='双手',title='核对分手或跨谱表',source='contact_staff',
                   bar=str(bar),priority=1,xml_index=first['score']['xml_index'],
                   input_id=first['input_id'],midi=first['midi'],
                   detail=f'{line}谱表有 {len(opposite)} 个音的画面和指尖轨迹均指向{hand}手。'
                          '请检查是否为跨谱表演奏，已保留原有声部。')


def reconcile(folder,report):
    """Give corroborated cases priority without turning occlusion into a deletion."""
    path = folder/'analysis/musical.json'
    plan = _read(path,None)
    if not plan:
        return
    by_id = {r['input_id']:r for r in report['notes']}
    conflicts = {r['input_id']:r for r in report['differences']
                 if r['input_id'] is not None and r.get('priority',0)>=3}
    extra = by_pitch(r for r in report['differences'] if r['kind']=='visual_only')
    # A retry has its own alignment. Rebuild just the video evidence without
    # renumbering any selectable audio corrections.
    plan['issues']=[i for i in plan['issues'] if i.get('source')!='contact_staff']
    for item in plan['issues']:
        if 'original_review' in item:
            item.update(item['original_review'])
        edit = item.get('edit')
        if not edit:
            continue
        item['original_review'] = {k:item[k] for k in ('detail','priority','edit')}
        i = edit['input_id']
        if i is None:
            if any(abs(a['onset_s']-edit['onset_s'])<.065 for a in extra.get(edit['midi'],[])):
                item.update(priority=3,detail=item['detail']+' 画面也检出了这次击键。')
            continue
        row=by_id.get(i,{})
        if edit['kind']=='audio_only' and (row.get('visual_id') is not None or _supported(row)):
            hint='画面有同音击键' if row.get('visual_id') is not None else '两组时间窗口和指尖位置都支持此音'
            item.update(priority=1,edit=None,detail=item['detail']+' '+hint+'，已取消删音建议。')
        elif i in conflicts and edit['kind']==conflicts[i]['kind']:
            hint=('画面未见对应击键，可能存在遮挡。' if edit['kind']=='audio_only'
                  else '画面与复核结果一致。')
            item.update(priority=3,detail=item['detail']+' '+hint)
    next_id=max((i['id'] for i in plan['issues']),default=-1)+1
    for j,item in enumerate(_staff_issues(report['notes']),next_id):
        plan['issues'].append(dict(item,id=j))
    plan['issues'].sort(key=lambda i:(-i['priority'],i['id']))
    counts=dict(issues=len(plan['issues']),categories=dict(Counter(i['category'] for i in plan['issues'])))
    if 'summary' in plan:
        plan['summary'].update(counts)
    temp=path.with_suffix('.temp')
    temp.write_text(json.dumps(plan,ensure_ascii=False,separators=(',',':')),encoding='utf8')
    publish_file(temp,path)
    return counts
