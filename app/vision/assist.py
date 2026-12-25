"""Optional analysis after the original unmarked edition is safely exported."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from threading import Event

import cv2
import torch

from engine import fingerprint, MANIFEST
from compute import memory_tight
from fingering.mapping import map_notes,attach
from fingering.review import candidates, save_json,save_tables
from fingering.writer import edition
from fusion.alignment import align
from fusion.confidence import classify, FINGER_MIN,HAND_MIN
from fusion.correction import differences
from fusion.matching import performance

from .calibration import resolve
from .keyboard import marked
from .pianolite import infer,decode,valid_ranges,write_csv
from .video import FPS


@contextmanager
def _tracking(source,cal,seconds,device,enabled,meta,emit):
    """Keep optional hand tracking isolated from note transcription and alignment."""
    if not enabled or cal.get('method')=='rectified':
        meta['mediapipe']=dict(status='fast' if not enabled else 'cropped')
        yield None
        return
    stop=Event()
    def run():
        from .hands import track
        return track(source,cal,seconds,device,stop)
    emit('MediaPipe · 在本机跟踪双手指尖…')
    with ThreadPoolExecutor(1,thread_name_prefix='contact') as pool:
        job=pool.submit(run) if (os.cpu_count() or 1)>=8 and not memory_tight() else None
        try:
            yield job.result if job else run
        finally:
            stop.set()


def observe(folder,source,device,meta,emit,manual=None,hint=None,seconds=None,cloud=None,compare=True):
    """Measure independent visual evidence. This stage never reads in-progress notation."""
    dest=folder/'vision'
    mid=folder/'performance.mid'
    audio=performance(mid)
    from .cloud import VisionCloud
    if cloud is None or cloud=='refresh':
        cloud=VisionCloud(meta,emit,refresh=cloud=='refresh')
    elif cloud is False:
        from responses import Settings
        cloud=VisionCloud(meta,emit,Settings(enabled=False))
    else:
        meta['cloud']=cloud.summary
    emit('自动定位键盘，检查黑键分组和键盘前沿…')
    localizer=None
    if manual is not None:
        cal,pic=resolve(source,manual,seconds)
    else:
        from .localize import Localizer
        localizer=Localizer(source,seconds,audio=audio,device=device,hint=hint,cloud=cloud,emit=emit,
                            hand_ranges=meta.get('hand_ranges_s'))
        try:
            cal,pic=localizer.resolve()
        finally:
            if localizer.rejections:
                save_json(dest/'localization.json',dict(checks=localizer.rejections))
        if cal.get('perspective'): meta['perspective']=cal['perspective']
    if meta.get('hand_ranges_s'):
        cal['hand_ranges_s']=meta['hand_ranges_s']
    save_json(dest/'calibration.json',cal)
    (dest/'keyboard.jpg').write_bytes(cv2.imencode('.jpg',marked(pic,limits=cal.get('visible_midi')))[1].tobytes())
    meta.update(cameras=len(cal.get('segments',[cal])),white_keys=cal.get('white_count',52),
                white_range=cal.get('white_range',[21,108]),visible_midi=cal.get('visible_midi',[21,108]))
    meta.update(calibration=cal['method'],model=MANIFEST['pianolite']['variant'],
                weights=MANIFEST['pianolite']['files'])
    emit(f'PianoLite 联合模型 · {device.upper()} · 识别画面中的按键与手指…')
    from .motion import KeyMotion
    tracker=KeyMotion()
    confirmation=[] if compare else None
    if compare:
        emit('跟踪手部运动，使用两组时间窗口核对指法…')
    net=localizer.net if localizer else None
    # The ONNX keyboard detector and its CPU arena are no longer needed.
    del localizer,pic
    with _tracking(source,cal,seconds,device,compare,meta,emit) as hands:
        rows,vis,stats,trusted=_analyze(source,cal,device,emit,seconds,net,tracker,confirmation,
                                       audio,hint,dest,meta,hands)
    return audio,cal,cloud,rows,vis,stats,trusted


def _analyze(source,cal,device,emit,seconds,net,tracker,confirmation,audio,hint,dest,meta,hands):
    meta['projection']=dict(cuda_frames=0,verified=0,fallback=None)
    p,f,good=infer(source,cal,device,emit,seconds,net=net,
                   tracker=tracker,confirmation=confirmation,projection=meta['projection'])
    flow=tracker.finish()
    vis=decode(p,f,good)
    write_csv(dest/'visual_notes.csv',vis)
    meta.update(visual_notes=len(vis),frames=len(good),usable_frames=int(good.any(axis=1).sum()))
    ranges=valid_ranges(good)
    save_json(dest/'visibility.json',dict(fps=FPS,valid_ranges_s=ranges,
        by_midi={str(k+21):valid_ranges(good[:,k]) for k in range(88)}))
    if device=='cuda':
        torch.cuda.empty_cache()
    emit('核对音画同步、连续同音和排版后的位置…')
    stats,pairs,trusted=align(audio,vis,good,hint)
    meta['alignment']=stats
    save_json(dest/'alignment.json',stats)
    rows=classify(audio,pairs,trusted,stats,p,f,good)
    from fusion.sequence import refine
    second=None
    if confirmation:
        import numpy as np
        p2,f2=(np.concatenate(chunks) for chunks in zip(*confirmation))
        confirmation.clear()
        second=classify(audio,pairs,trusted,stats,p2,f2,good)
        del p2,f2
    meta['trajectory']=refine(rows,f,good,flow,second)
    del p,f
    if hands and second:
        emit('核对双窗口判断与逐帧指尖位置…')
        try:
            from fusion.contact import review
            result=review(rows,second,stats,hands(),good)
            result['version']=MANIFEST['mediapipe']['package']
            meta['mediapipe']=result
            emit(f"指尖复核 · 补充 {result['promoted']} 处，{result['deferred']} 处冲突留待确认。")
        except Exception as exc:
            meta['mediapipe']=dict(status='fallback',reason=type(exc).__name__)
            emit('指尖复核未完成，保留 PianoLite 的候选。'+type(exc).__name__)
    return rows,vis,stats,trusted


def assist(folder,source,pieces,device,meta,emit,manual=None,hint=None,seconds=None,
           cloud=None,compare=True,*,observation=None,music=None,submit_draft=None):
    dest=folder/'vision'
    mid=folder/'performance.mid'
    if observation is None:
        observation=observe(folder,source,device,meta,emit,manual,hint,seconds,cloud,compare)
    audio,cal,cloud,rows,vis,stats,trusted=observation
    locations=map_notes(folder,pieces,audio)
    attach(rows,locations)
    hand_stats=meta.get('mediapipe',{})
    if 'promoted' in hand_stats:
        hand_stats['mapped_added']=sum(bool(r.get('score') and r.get('finger')) and
            (r.get('contact') or {}).get('action')=='added' for r in rows)
    cloud.review(rows,source,cal)
    issues=differences(rows,vis,stats,trusted)
    from fusion.consensus import attach_evidence,reconcile
    issues,meta['consensus']=attach_evidence(folder,rows,issues,vis,stats)
    stat=source.stat()
    report=dict(schema=1,video=str(source),video_size=stat.st_size,video_mtime_ns=stat.st_mtime_ns,
                calibration=cal,midi_sha256=fingerprint(mid),xml_sha256=fingerprint(folder/'score.musicxml'),
                alignment=stats,min_hand=HAND_MIN,min_finger=FINGER_MIN,
                mediapipe=hand_stats,notes=rows,differences=issues)
    save_tables(dest,report)
    counts=reconcile(folder,report)
    if counts and music is not None:
        music.update(counts)
    labels=candidates(report)
    meta.update(status='ready',mapped=len(locations),hand_candidates=sum(bool(r['hand']) for r in rows),
                candidates=len(labels),differences=len(issues))
    if labels:
        emit(f'找到 {len(labels)} 处指法候选，正在另存未校对稿…')
        if submit_draft is not None:
            return submit_draft(lambda:edition(folder,report,labels,emit,draft=True))
        _,meta['draft']=edition(folder,report,labels,emit,draft=True)
    else:
        emit('没有通过筛选的指法候选。可回看视频手动标注。')
