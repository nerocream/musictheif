"""Bridge immutable bar observations to the existing in-window score editor."""
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

from engine import fingerprint
from fingering.review import read_json


def attach(folder,report,digest):
    """Add evidence only to the matching edition. Leave hand IDs and edits alone."""
    dest = folder/'waterfall'
    if not (dest/'events.json').is_file():
        return {}
    try:
        meta = read_json(folder/'run.json')
        info = meta['waterfall']
        if info['status'] not in ('aligned','visual'):
            return {}
        plan = read_json(folder/'analysis/musical.json')
        if (plan['xml_sha256']!=digest or fingerprint(folder/'performance.mid')!=plan['midi_sha256']
                or fingerprint(dest/'visual.mid')!=info['sha256']):
            return {}
        data = read_json(dest/'events.json')
        proof = read_json(dest/'comparison.json')
        geometry = read_json(dest/'scene.json')['segments']
        for name,expected in info.get('evidence',{}).items():
            if name not in ('scene.json','comparison.json','events.json') or fingerprint(dest/name)!=expected:
                return {}
        rows = read_json(folder/'analysis/articulation.json')
        events = defaultdict(list)
        additions = []
        for event in data['events']:
            events[event['midi']].append(event)
        times = {k:[r['onset_s'] for r in group] for k,group in events.items()}
        def near(p,t):
            group = events[p]
            i = bisect_left(times[p],t-.001)
            return group[i] if i<len(group) and abs(group[i]['onset_s']-t)<.001 else None
        def evidence(event):
            board = geometry[event['segment']]['board']
            period = data['segments'][event['segment']]['tracking']['frame_period_s']
            return dict(video_s=event['onset_s'],bar_x=event['x'],bar_line=board['line'],
                        bar_step=board['step'],frame_size=[board['width'],board['height']],period_s=period)
        linked = {r['input_id']:r for r in data['events'] if r.get('trusted') and 'input_id' in r}
        bars = {}
        for item in rows:
            if 'xml_index' not in item:
                continue
            event = (near(item['midi'],item['onset_s']) if meta.get('visual_only')
                     else linked.get(item['input_id']))
            if event and event['midi']==item['midi']:
                bars[item['xml_index']] = evidence(event)
        confirmed = set(proof['confirmed'])
        # Never offer to delete a note which a reliable bar supports. Preserve
        # the original IDs of unrelated hand-derived differences.
        diffs = [d for d in report['differences'] if not (
            d['kind']=='audio_only' and d['input_id'] in confirmed)]
        for index,r in enumerate(proof['additions']):
            event = near(r['midi'],r['video_s'])
            if not event or not event.get('trusted') or not event['reliable']:
                continue
            if any(d['kind']=='visual_only' and d['midi']==r['midi'] and
                   abs(d['onset_s']-r['onset_s'])<.065 for d in diffs):
                continue
            additions.append(dict(evidence(event),id=f'bar-{index}',input_id=None,score=None,
                                  kind='visual_only',midi=r['midi'],onset_s=r['onset_s'],
                                  offset_s=r['offset_s'],velocity=72,manual_only=True,
                                  explanation='多条扫描线均记录到下落音条，没找到对应的演奏起音。请核对后再补音。'))
        if not bars and not additions:
            return {}
        if not report.get('video'):
            size,stamp = meta['scene']['video_stamp']
            report.update(video=meta['scene']['video'],video_size=size,video_mtime_ns=stamp,
                          midi_sha256=plan['midi_sha256'])
        report['differences'] = sorted(diffs+additions,key=lambda d:d['onset_s'])
        return bars
    except (AttributeError,IndexError,KeyError,OSError,TypeError,ValueError):
        # A missing optional evidence file must never lock a user out of editing.
        return {}


def strip(report,item,t):
    """Three native-PTS crops on either side of the selected key's strike line."""
    import cv2
    import numpy as np
    from vision.video import timed_frames
    source = Path(report['video'])
    stat = source.stat()
    if (stat.st_size,stat.st_mtime_ns)!=(report['video_size'],report['video_mtime_ns']):
        raise ValueError('视频已更改，请重新核对原文件。')
    w,h = map(int,item['frame_size'])
    x,line,d = float(item['bar_x']),int(item['bar_line']),float(item['bar_step'])
    if not (0<=x<w<=1280 and 0<line<h<=1080 and 2<d<=w/5):
        raise ValueError('音条位置已失效。')
    span = min(w,round(d*10))
    left = max(0,min(w-span,round(x-span*.5)))
    top,bottom = max(0,round(line-d*6)),min(h,round(line+3*d))
    targets = [max(0.,t-.13),t,t+.13]
    result = [None]*3
    stamps = []
    with timed_frames(source,(w,h),start=max(0,t-.21),duration=.43,band=(top,bottom)) as stream:
        for at,frame in stream:
            stamps.append(at)
            for i,target in enumerate(targets):
                if result[i] is None or abs(at-target)<abs(result[i][0]-target):
                    result[i] = at,frame[:,left:left+span].copy()
    if not result[0]:
        raise ValueError('此处没有视频画面。')
    shots = []
    for at,frame in result:
        tile = cv2.resize(frame,(268,224),interpolation=cv2.INTER_LINEAR)
        cx,y = round((x-left)*268/span),round((line-top)*224/(bottom-top))
        cv2.line(tile,(0,y),(267,y),(0,182,251),1)
        cv2.arrowedLine(tile,(cx,8),(cx,30),(0,180,255),2,tipLength=.4)
        for ink,width in [((0,0,0),3),((255,255,255),1)]:
            cv2.putText(tile,f'{at:.3f} s',(7,214),cv2.FONT_HERSHEY_SIMPLEX,.52,ink,width,cv2.LINE_AA)
        shots.append(tile)
    gap = np.full((224,4,3),240,np.uint8)
    index = stamps.index(result[1][0])
    neighbors = [stamps[max(0,index-1)],stamps[index],stamps[min(len(stamps)-1,index+1)]]
    return cv2.cvtColor(np.hstack((shots[0],gap,shots[1],gap,shots[2])),cv2.COLOR_BGR2RGB),neighbors
