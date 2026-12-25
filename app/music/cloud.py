"""Optional anonymous, bounded symbolic review through the same Responses budget."""
import json

from fingering.review import read_json,save_json
from responses import APIError

PROMPT = """Review only the numbered piano notation doubts below. Each sample is a category,
key signature in fifths, meter, and up to 16 notes [quarter from bar start, MIDI pitch,
staff, voice, duration in quarters, timing deviation in quarter notes]. A comparison bar
may be included for a repeated phrase. Do not invent or edit notes, names or fingerings.
Reply only as JSON {"checks":[{"id":0,"result":"inspect"}]}. Allowed result:
inspect (check the notation), intentional (likely deliberate), uncertain. Only supplied IDs.
"""
CATEGORIES = {'调性':'key','双手':'voices','节奏':'timing','乐句':'phrase'}
VERDICT = {'inspect':'建议复查','intentional':'可能是有意变化','uncertain':'无法确定'}


def snippets(plan,notes):
    bars = {b['bar']:b for b in plan['bars']}
    def excerpt(b):
        points = []
        for n in notes:
            if n.get('bar')!=b['bar'] or len(points)>=16:
                continue
            offset = round(n['q']-b['q'],3)
            duration = (n['written_end_s']-b['start_s'])*b['bpm']/60-offset
            error = (n['onset_s']-b['start_s'])*b['bpm']/60-offset
            voice = int(n['voice']) if str(n['voice']).isdigit() else 0
            points.append([offset,int(n['midi']),int(n['staff']),voice,
                           round(max(0,n.get('duration_q',duration)),3),round(n.get('error_q',error),3)])
        return points
    out = []
    seen = set()
    for r in plan['issues']:
        b = bars.get(r['bar'])
        category = CATEGORIES.get(r['category'])
        if not b or not category or (category,b['bar']) in seen:
            continue
        seen.add((category,b['bar']))
        sample = dict(id=int(r['id']),category=category,fifths=int(b['fifths']),
                      meter=[int(x) for x in b['meter'].split('/')],notes=excerpt(b))
        other = bars.get(r.get('related'))
        if other:
            sample['compare'] = excerpt(other)
        if sample['notes']:
            out.append(sample)
        if len(out)>=6:
            break
    return out


def parse_checks(value,allowed):
    entries = value.get('checks')
    if not isinstance(entries,list) or len(entries)>len(allowed):
        raise APIError('接口的乐谱复核条目无效。')
    checked = []
    seen = set()
    for e in entries:
        if (not isinstance(e,dict) or type(e.get('id')) is not int or e['id'] not in allowed
                or e['id'] in seen or e.get('result') not in tuple(VERDICT)):
            raise APIError('乐谱复核返回了未知位置或结论。')
        checked.append(dict(id=e['id'],result=e['result']))
        seen.add(e['id'])
    return dict(checks=checked)


def review_symbols(folder,client):
    path = folder/'analysis/musical.json'
    if not client.active or not path.is_file():
        return
    try:
        plan = read_json(path)
        samples = snippets(plan,read_json(folder/'analysis/articulation.json'))
        if not samples:
            return
        ids = {s['id'] for s in samples}
        prompt = PROMPT + json.dumps(samples,separators=(',',':'),allow_nan=False)
        result = client._ask(prompt,[],lambda r:parse_checks(r,ids),symbols=True)
        if result:
            flags = {x['id']:x['result'] for x in result['checks']}
            for issue in plan['issues']:
                if issue['id'] in flags:
                    issue['cloud'] = VERDICT[flags[issue['id']]]
            save_json(path,plan)
            client.summary['score_checks'] = len(flags)
    except APIError as exc:
        client._fail(str(exc))
    except Exception:
        client._fail('无法核对匿名乐谱片段，已保留本地判断。')
