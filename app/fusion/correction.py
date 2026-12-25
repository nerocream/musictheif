"""Offer evidence, then apply only user-selected changes to a new performance MIDI."""
from bisect import bisect_left,bisect_right
from collections import defaultdict,deque
import math
import mido

from .matching import by_pitch,performance
from engine import fingerprint


def differences(rows,visual,align,trusted):
    shift,rate=align['shift_s'],align['rate']
    seen={r['visual_id'] for r in rows if r['visual_id'] is not None}
    source=by_pitch(rows)
    times={p:[r['onset_s'] for r in group] for p,group in source.items()}
    local=[a['onset_s'] for a in rows if a['input_id'] in trusted]
    result=[]
    for row in rows:
        i=row['input_id']
        if i not in trusted or row.get('reason')=='out_of_view':
            continue
        item=dict(input_id=i,midi=row['midi'],onset_s=row['onset_s'],video_s=row['video_s'],
                  offset_s=row['offset_s'],velocity=row['velocity'],score=row['score'])
        if row['visual_id'] is None:
            result.append(dict(item,kind='audio_only'))
            continue
        v=visual[row['visual_id']]
        end=(v['offset_s']-shift)/rate
        if v['release_seen'] and row['offset_s']-end>.15 and end>row['onset_s']+.035:
            result.append(dict(item,kind='early_release',proposed_end=round(end,5)))
    for v in visual:
        if v['id'] in seen or not v['visible'] or v['onset_prob']<.80 or not v['release_seen']:
            continue
        t=(v['onset_s']-shift)/rate
        end=(v['offset_s']-shift)/rate
        p=v['midi']
        same=times.get(p,[])
        # Only suggest a genuinely distinct, in-range note near verified sync.
        if (t<0 or end<=t+.035 or bisect_left(same,t-.095)<bisect_right(same,t+.095)
                or bisect_left(local,t-1.5)==bisect_right(local,t+1.5)):
            continue
        result.append(dict(input_id=None,midi=p,kind='visual_only',onset_s=round(t,5),
                           video_s=v['onset_s'],offset_s=round(end,5),score=None,
                           velocity=max(1,min(127,round(v['velocity'])))))
    result.sort(key=lambda x:x['video_s'])
    for i,r in enumerate(result):
        r['id']=i
    return result


def _timeline(midi):
    events=[]
    for tid,track in enumerate(midi.tracks):
        tick=0
        for j,msg in enumerate(track):
            tick+=msg.time
            events.append((tick,tid,j,msg))
    events.sort(key=lambda r:r[:3])
    active=defaultdict(deque)
    notes=[]
    tpq=midi.ticks_per_beat
    tempo,seconds,last=500000,0.,0
    tempos=[(0.,0,tempo)]
    for tick,tid,j,m in events:
        seconds+=mido.tick2second(tick-last,tpq,tempo)
        last=tick
        if m.type=='set_tempo':
            tempo=m.tempo
            tempos.append((seconds,tick,tempo))
        if m.type in ('note_on','note_off'):
            key=(tid,m.channel,m.note)
            if m.type=='note_on' and m.velocity>0:
                note=[tid,j,tick,m,None,None]
                notes.append(note)
                active[key].append(note)
            elif active[key]:
                beg=active[key].popleft()
                if tick>beg[2]:
                    beg[4:]=[j,tick]
    def to_tick(t):
        if not math.isfinite(t) or t<0:
            raise ValueError('修订时间无效。')
        at,start,bpm=tempos[bisect_right([a[0] for a in tempos],t)-1]
        return start+round(mido.second2tick(t-at,tpq,bpm))
    return [n for n in notes if n[4] is not None],events,to_tick


def apply_changes(source,dest,report,selected):
    if fingerprint(source)!=report['midi_sha256']:
        raise ValueError('演奏 MIDI 已发生改变，请重新生成复核清单。')
    edits=[e for e in report['differences'] if str(e['id']) in selected]
    if not edits or len(edits)!=len(selected):
        raise ValueError('请选择清单中需要确认的改音项。')
    mid=mido.MidiFile(str(source))
    notes,events,to_tick=_timeline(mid)
    if len(notes)!=len(report['notes']):
        raise ValueError('MIDI 事件数与记录不同。')
    for row,n in zip(report['notes'],notes):
        if n[3].note!=row['midi'] or n[2]!=to_tick(row['onset_s']):
            raise ValueError('原始音符时间与编号不匹配。')
    removed=set()
    moved={}
    extra=[]
    for e in edits:
        if e['kind']=='visual_only':
            start,end=to_tick(e['onset_s']),to_tick(e['offset_s'])
            pitch=e['midi']
            if start>=end or end>events[-1][0]:
                raise ValueError('补音超出演奏范围。')
            if any(pitch==p and start<b and end>a for p,a,b,_,_ in extra):
                raise ValueError('补音之间发生同音重叠。')
            for _,_,a,m,_,b in notes:
                if m.note==pitch and start<b and end>a:
                    raise ValueError('补音与原音重叠，请先在 MIDI 中手动核对。')
            closest=min(notes,key=lambda n:abs(n[2]-start))
            extra.append((pitch,start,end,closest[0],e['velocity']))
            continue
        tid,j,start,msg,k,end=notes[e['input_id']]
        if msg.note!=e['midi']:
            raise ValueError('要修改的音高与演奏记录不符。')
        if e['kind']=='audio_only':
            removed.update({(tid,j),(tid,k)})
        elif e['kind']=='early_release':
            new=to_tick(e['proposed_end'])
            if not start<new<end:
                raise ValueError('修改后的松键时间无效。')
            if any(n[3].note==msg.note and n[2]!=start and n[2]<new and n[5]>start for n in notes):
                raise ValueError('同音交叠，无法安全修改松键。')
            moved[(tid,k)]=new
        else:
            raise ValueError('未知的修订类型。')
    by_track=defaultdict(list)
    for tick,tid,j,m in events:
        if (tid,j) not in removed and m.type!='end_of_track':
            at=moved.get((tid,j),tick)
            by_track[tid].append((at,j,m))
    for pitch,start,end,tid,vel in extra:
        channel=min((n for n in notes if n[0]==tid),key=lambda n:abs(n[2]-start))[3].channel
        for at,kind,value,order in [(start,'note_on',vel,len(mid.tracks[tid])),(end,'note_off',0,-1)]:
            by_track[tid].append((at,order,mido.Message(kind,note=pitch,velocity=value,channel=channel)))
    for tid,track in enumerate(mid.tracks):
        finish=sum(m.time for m in track)
        last=0
        track.clear()
        for tick,j,m in sorted(by_track[tid],key=lambda r:r[:2]):
            track.append(m.copy(time=tick-last))
            last=tick
        track.append(mido.MetaMessage('end_of_track',time=max(0,finish-last)))
    with dest.open('xb') as fp:
        mid.save(file=fp)
    if len(performance(dest))!=len(notes)-len(removed)//2+len(extra):
        raise ValueError('改音后按键总数与预期不一致，已停止。')
