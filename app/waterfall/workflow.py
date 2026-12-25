"""Independent visual evidence and optional performance for silent videos."""
from pathlib import Path
import shutil
from report_privacy import error_report

import mido

from engine import fingerprint
from fingering.review import save_json

DEFAULT_VELOCITY = 72
FILES = ('scene.json','events.json','comparison.json','visual.mid','diagnostic.log')


def write_midi(events,path):
    """Use absolute ticks, retain initial silence and end a key before its retrigger."""
    mid = mido.MidiFile(type=0,ticks_per_beat=1000)
    track = mid.add_track()
    # The implicit MIDI timebase is 2,000 ticks/sec. An explicit fixed tempo
    # would be mistaken for an authored beat grid when re-imported into DuET.
    changes = []
    for event in events:
        a = round(event['onset_s']*2000)
        z = max(a+1,round(event['offset_s']*2000))
        p = event['midi']
        changes += [(a,1,p,int(event.get('velocity',DEFAULT_VELOCITY))),(z,0,p,0)]
    tick = 0
    for t,on,p,velocity in sorted(changes):
        track.append(mido.Message('note_on' if on else 'note_off',note=p,
                                  velocity=velocity,time=t-tick))
        tick = t
    with path.open('xb') as fp:
        mid.save(file=fp)


def probe(src,folder,meta,emit,*,fingers,bars,manual=None,force_hands=False,sheet=True):
    """Return the shared scene and whether full, potentially costly hand analysis is useful."""
    from vision.scene import inspect_video
    scene = inspect_video(src,fingers=fingers and not force_hands,bars=bars,manual=manual,sheet=sheet)
    info = scene.info
    if force_hands:
        info['hands'] = dict(status='forced')
    hands = info['hands']['status']
    run = fingers and hands not in ('absent','static','off')
    stat = Path(src).stat()
    meta['scene'] = dict(video=str(src),samples=len(scene.samples),hands=hands,
                         video_stamp=[stat.st_size,stat.st_mtime_ns],
                         hand_hits=info['hands'].get('hits',0),keyboard_samples=info['keyboard_samples'],
                         regions=len(info['regions']),duration_s=info['duration_s'],
                         has_audio=info['has_audio'],fingers_requested=fingers,sheet_requested=sheet,
                         hand_ranges_s=info['hands'].get('ranges_s',[]))
    if bars:
        dest = folder/'waterfall'
        dest.mkdir(exist_ok=True)
        save_json(dest/'scene.json',info)
        meta['waterfall'] = dict(status='pending' if scene.boards else 'not_found',
                                 manual=bool(manual),segments=len(scene.boards))
    if hands in ('absent','static'):
        emit('抽样未见手部演奏动作，跳过全片手部跟踪和云端识图。')
    elif meta['scene']['hand_ranges_s']:
        emit('检测到间歇出现的手部，仅在相关时段跟踪指法。')
    elif hands=='detected':
        emit('检测到演奏手部，将独立识别指法。')
    elif run and hands!='forced':
        emit('手部画面不确定，保留完整指法检查。')
    if bars and not scene.boards:
        emit('未找到稳定的下落音条，跳过瀑布流识别。')
    return scene,run


def analyze(src,folder,meta,scene,emit,hint=None):
    from fusion.matching import performance
    from .tracker import extract
    from .alignment import assign,comparison
    dest = folder/'waterfall'
    mid = folder/'performance.mid'
    audio = performance(mid) if mid.is_file() else []
    info = meta['waterfall']
    events,segments,unplaced = [],[],[]
    tracks = extract(src,scene,emit,audio=audio,hint=hint)
    for i,((_,_,board),(rows,stats)) in enumerate(zip(scene.boards,tracks)):
        placed,sync = assign(board,rows,audio,hint)
        if not placed and rows:
            unplaced.extend(dict(row,segment=i) for row in rows)
        events.extend(dict(row,segment=i) for row in placed)
        segments.append(dict(index=i,tracking=stats,alignment=sync))
    save_json(dest/'events.json',dict(schema=1,clock='video_seconds',segments=segments,
                                     events=events,unplaced=unplaced))
    if not events:
        if unplaced:
            info.update(status='uncertain',reason='音条可见，无法确定绝对八度。请校准键盘范围。')
        else:
            info.update(status='not_found',reason='未检测到连续向下经过触键线的音条。')
        emit(info['reason'])
        return
    evidence = comparison(events,audio)
    if audio:evidence['performance_sha256']=fingerprint(mid)
    synced = sum(s['alignment']['status']=='aligned' for s in segments)
    matched = sum(s['alignment'].get('matched',0) for s in segments)
    if not audio and (unplaced or len(events)<2 or sum(r['reliable'] for r in events)<.5*len(events)):
        info.update(status='uncertain',reason='无音轨且音条证据不足，请校准键盘和触键线后重试。')
        emit(info['reason'])
        return
    # Keep a separate export on the video clock. Do not use it to replace an
    # existing acoustic or paired performance, including its pedal and velocities.
    visual = dest/'visual.mid'
    write_midi(events,visual)
    save_json(dest/'comparison.json',evidence)
    state = 'aligned' if synced else 'mismatch' if audio else 'visual'
    info.update(status=state,events=len(events),unplaced=len(unplaced),matched=matched,
                agreed=len(evidence['confirmed']),additions=len(evidence['additions']),
                repeats=len(evidence['repeats']),aligned_segments=synced,
                sha256=fingerprint(visual),default_velocity=DEFAULT_VELOCITY)
    info['evidence'] = {name:fingerprint(dest/name) for name in ('scene.json','events.json','comparison.json')}
    if not audio:
        shutil.copyfile(visual,mid)
        meta['visual_only'] = True
        emit(f'按 {len(events)} 次音条触键制谱。统一回放力度 {DEFAULT_VELOCITY}，不推测踏板。')
    elif synced:
        emit(f'瀑布流 · 读到 {len(events)} 个音，匹配 {matched} 次。差异单独保留供复核。')
    else:
        info['reason'] = '音画未可靠对齐，保留演奏原稿和独立音条 MIDI。'
        emit(info['reason'])


def log_error(folder,meta,emit,error):
    folder = Path(folder)/'waterfall'
    folder.mkdir(exist_ok=True)
    (folder/'diagnostic.log').write_text(error_report(),encoding='utf8')
    reason = '画面读取未完成。'+(str(error) or type(error).__name__)
    meta['waterfall'] = dict(status='fallback',reason=reason[:240])
    emit(reason[:240])
