"""Entry point for a local, file-oriented, restartable piano transcription job."""
from datetime import datetime
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
import argparse
import gc
import json
import os
from pathlib import Path,PureWindowsPath
import re
import shutil
import sys
import time
import warnings

# Isolated Python omits the script directory from the module search path.
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parent))

from report_privacy import error_report,redacted

import mido
from engine import ROOT, DATA, MANIFEST, setup, transcribe_media, compose, fingerprint, publish_file
from engrave import render
from links import download, URL, score_title
from sources import temporary_video,mark_released,can_fetch,project_video

MIDI = {'.midi','.mid'}
VIDEO = {'.mp4','.mov','.mkv','.avi','.webm','.m4v','.flv','.m4s','.ts'}
MEDIA = {'.mp3','.wav','.aac','.ogg','.flac','.m4a','.opus','.aif','.aiff','.wma',
         *VIDEO}
XML = {'.musicxml','.xml'}
PDF = {'.pdf'}

def task_root(src,base):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', src.stem)[:62].strip(' .') or 'score'
    if PureWindowsPath(stem).is_reserved():stem='_'+stem
    return base/stem


def new_directory(src, base):
    parent = task_root(src,base)
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S') + "-" + src.suffix[1:].lower()
    for i in range(1, 10000):
        folder = parent / (stamp if i == 1 else f"{stamp}-{i}")
        try:
            folder.mkdir(parents=True, exist_ok=False)
            return folder
        except FileExistsError:
            continue
    raise FileExistsError("无法分配独立的输出目录。")

def midi_stats(file):
    midi = mido.MidiFile(str(file))
    if midi.type == 2 or midi.ticks_per_beat <= 0:
        raise ValueError("请选择同步的 0 或 1 型 MIDI，并使用正常的 PPQ 时间格式。")
    notes = sum(m.type=="note_on" and m.velocity>0 for m in midi)
    pedals = sum(m.type=="control_change" and m.control==64 for m in midi)
    if not notes:
        raise ValueError("MIDI 没有有效的按键事件。")
    return {"note_ons":notes, "cc64_events":pedals, "midi_seconds":round(midi.length,3)}

def can_overlap(device):
    from compute import memory_tight
    if (os.cpu_count() or 1)<8 or memory_tight(1152 if device=='cuda' else 1664):
        return False
    if device=='cuda':
        import torch
        try:
            return torch.cuda.mem_get_info()[0]>=3*1024**3
        except RuntimeError:
            return False
    return (os.cpu_count() or 1)>=12


def process(src, *, base=DATA/"output", device='auto', title=None, emit=print,
            vision=True, video=None, calibration=None, offset=None,local_copy=None,cloud=None,compare=True,
            cloud_music=False,feedback=True,reuse=True,waterfall=None,bar_calibration=None,sheet=None,
            reference_midi=None,_origin=None):
    # Preserve the existing explicit audio-only API. The desktop passes both
    # options independently, including automatic bars with fingering off.
    waterfall = bool(vision if waterfall is None else waterfall) or bar_calibration is not None
    sheet = bool(vision if sheet is None else sheet)
    want_video = vision or waterfall or sheet
    origin=_origin
    if origin is None and URL.search(str(src)):
        if reference_midi is not None:
            raise ValueError('请为本地 PDF 选择演奏 MIDI。')
        if video is not None:
            raise ValueError('单个视频链接无需另配视频。')
        with temporary_video(src,emit,local_copy,fetch=download,audio_only=not want_video) as (path,origin):
            result=process(path,base=base,device=device,title=title or score_title(origin['title']),
                           emit=emit,vision=vision,calibration=calibration,offset=offset,
                           cloud=cloud,compare=compare,cloud_music=cloud_music,feedback=feedback,reuse=reuse,
                           waterfall=waterfall,bar_calibration=bar_calibration,sheet=sheet,_origin=origin)
        if origin.get('temporary'):
            mark_released(result)
        return result
    elif local_copy:
        raise ValueError('请同时提供对应的单条视频链接。')
    src = Path(src).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"找不到输入文件 {src}")
    ext = src.suffix.lower()
    if ext not in MEDIA | MIDI | XML | PDF:
        raise ValueError(f"不支持此格式 {ext}。可使用音视频、MIDI、MusicXML 或 PDF。")
    mode = "pdf" if ext in PDF else "midi" if ext in MIDI else "musicxml" if ext in XML else "media"
    if reference_midi is not None:
        reference_midi=Path(reference_midi).resolve()
        if mode!='pdf' or reference_midi.suffix.lower() not in MIDI:
            raise ValueError('请为本地 PDF 选择演奏 MIDI。')
    if mode=='pdf':
        device='cpu'
        cloud=cloud_music=compare=feedback=waterfall=False
        sheet=True
    if video is not None and (ext in VIDEO|XML|PDF or not want_video):
        raise ValueError("配对视频仅适用于单独的音频或演奏 MIDI。")
    picture=Path(video).resolve() if video else (src if want_video and ext in VIDEO else None)
    visual=picture if vision else None
    if (picture is None and (offset is not None or bar_calibration is not None)
            or calibration is not None and visual is None):
        raise ValueError('四角和偏移设置需要视频。')
    started=time.perf_counter()
    from reuse import signature,find,publish
    key=None
    try:
        key=signature(src,origin,picture,mode,title or src.stem,device,compare,feedback,cloud,
                      cloud_music,calibration,offset,fingers=bool(vision if mode=='pdf' else visual),
                      bars=bool(waterfall and picture),bar_calibration=bar_calibration,
                      sheet=bool(mode=='pdf' or sheet and picture),reference_midi=reference_midi)
        if reuse and key:
            previous=find(task_root(src,Path(base).resolve()),key)
            if previous:
                emit(f'输出目录 {previous}')
                emit(f'复用已核对的同一份素材和乐谱，保留已有工作稿。用时 {time.perf_counter()-started:.2f} 秒。')
                return previous
    except (OSError,RuntimeError,ValueError,TypeError,AttributeError):
        key=None
    folder = new_directory(src, Path(base).resolve())
    meta = dict(status="running", source=str(src), mode=mode, title=title or src.stem,
                output=str(folder), started=datetime.now().astimezone().isoformat(),
                transkun=None, duet=None, musescore=MANIFEST['musescore']['version'], timings={})
    # Keep the original choices separate from the stages the scene can run.
    # Never persist the job arguments themselves (they can include API data).
    meta['requested']=dict(vision=bool(vision if mode=='pdf' else visual),sheet=bool(mode=='pdf' or picture and sheet),
                           waterfall=bool(picture and waterfall),compare=bool(compare),
                           feedback=bool(mode=='media' and compare and feedback),
                           cloud_music=bool(mode!='musicxml' and cloud_music))
    if origin:
        meta['origin']=origin
    if ext in VIDEO or picture:
        meta['fingering']=bool(visual)
        if not picture:
            emit('仅制作乐谱，已跳过画面识别和指法标注。')
        if not (origin or {}).get('temporary'):
            recording=picture or src
            if recording.is_file():
                stat=recording.stat()
                meta['source_stamp' if recording==src else 'video_stamp']=[stat.st_size,stat.st_mtime_ns]
    def save():
        meta['elapsed_s'] = round(time.perf_counter()-started, 2)
        temp = folder/"run.partial.json"
        temp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding='utf8')
        publish_file(temp,folder/"run.json")
    def stage(key, text):
        meta["stage"] = key
        save()
        emit(text)
        return time.perf_counter()
    def done(t):
        meta['timings'][meta['stage']] = round(time.perf_counter()-t, 2)
        save()
    def complete():
        if concurrent:
            meta['parallel_s']=dict(concurrent)
        meta.update(status='complete',stage='complete')
        try:
            publish(meta,folder,key)
        except (OSError,ValueError,TypeError):
            pass
        save()
        s=meta['score']
        emit(f"完成 · {s['bars']} 小节 · {s['pdf_pages']} 页 · 用时 {meta['elapsed_s']} 秒")
        return folder
    sheet_work=ExitStack()
    sheet_pending=None
    def read_sheet(primary,*,defer=False):
        from scorevideo.workflow import recognize,log_error
        t=stage('scorevideo','正在本机读取画面上的五线谱…')
        try:
            options={'pending':sheet_pending} if sheet_pending is not None else {}
            return recognize(picture,scene,folder,meta,emit,primary=primary,
                             fingers=bool(vision),defer=defer,**options)
        except Exception as exc:
            log_error(folder,meta,emit,exc)
            if primary:
                raise ValueError('没有可用的演奏音轨。'+meta['scorevideo']['reason']) from exc
        finally:
            sheet_work.close()
            done(t)
    pool=ThreadPoolExecutor(2,thread_name_prefix='analysis')
    observation=reference=draft_job=None
    concurrent={}
    def prepare(name,fn,*args):
        start=time.perf_counter()
        try:
            return fn(*args)
        finally:
            concurrent[name]=round(time.perf_counter()-start,2)
    try:
        emit(f'输出目录 {folder}')
        mid = folder / 'performance.mid'
        scene=None
        has_sheet=False
        if mode=='pdf':
            t=stage('pdf','正在本机读取 PDF 五线谱…')
            from scorepdf.workflow import recognize
            recognize(src,folder,meta,emit,fingers=bool(vision),reference=reference_midi,reuse=reuse)
            done(t)
            return complete()
        if mode == 'musicxml':
            stage('xml', '读取已有乐谱，跳过两套模型。')
            shutil.copyfile(src,folder/"score.musicxml")
        else:
            if picture:
                t = stage('scene','正在本机抽样检查视频画面…')
                try:
                    from waterfall.workflow import probe
                    scene,run_hands = probe(picture,folder,meta,emit,fingers=bool(vision),bars=waterfall,
                                            manual=bar_calibration,force_hands=calibration is not None,
                                            sheet=sheet)
                    has_sheet=bool(sheet and scene.info.get('regions'))
                    if has_sheet:
                        emit('发现数字五线谱，将独立识谱并保留可核对的画面片段。')
                    elif sheet:meta['scorevideo']=dict(status='not_found')
                    if not run_hands:
                        visual=None
                        meta['fingering']=False
                except Exception as ex:
                    if bar_calibration is not None:
                        raise
                    meta['scene']=dict(status='fallback',video=str(picture),reason=str(ex)[:240])
                    emit('无法预判画面，继续原有制谱流程。')
                done(t)
            silent=bool(scene and picture==src and scene.info.get('has_audio') is False)
            candidate=bool(waterfall and scene and scene.boards)
            if silent and not candidate and sheet:
                # A short score between two sparse samples is still usable.
                # A screen-only input doesn't need Transkun, DuET or torch.
                scene.samples.clear()
                if visual:
                    emit('无可核对的演奏时间，仅检查画面中的印刷指法。')
                read_sheet(True)
                return complete()
            t = stage('load', '正在准备本地模型环境…')
            device = setup(device)
            import torch
            meta["device"] = device
            meta['compare'] = bool(compare)
            meta["torch"] = str(torch.__version__)
            if device == 'cuda':
                meta["gpu"] = torch.cuda.get_device_name(0)
                torch.cuda.reset_peak_memory_stats()
            done(t)
            if mode == "media" and not silent:
                if has_sheet and can_overlap(device):
                    # The optical reader uses the source file and frame size,
                    # never the shared previews, the MIDI or concurrent metadata.
                    from compute import cores,memory_tight
                    if (device=='cuda' or cores()>=12) and not memory_tight(3072):
                        try:
                            from scorevideo.workflow import prefetch
                            def submit_sheet(fn,*args):
                                return pool.submit(prepare,'sheet_read',fn,*args)
                            sheet_pending=sheet_work.enter_context(prefetch(picture,scene,emit,submit_sheet))
                        except (OSError,ImportError,RuntimeError):
                            # The ordinary sequential reader remains available.
                            sheet_pending=None
                t = stage('transkun', f'Transkun v2 No Ext · {device.upper()} · 校验权重并提取音轨…')
                with warnings.catch_warnings():
                    warnings.filterwarnings("ignore", message=r"torch.utils.checkpoint: the use_reentrant.*")
                    warnings.filterwarnings("ignore", message=r"None of the inputs have requires_grad.*")
                    meta['transcription_check']={}
                    try:
                        meta['audio_seconds'] = transcribe_media(src, mid, device, emit,compare=compare,
                                                                 metrics=meta['transcription_check'])
                    except ValueError as exc:
                        if not (candidate or has_sheet) or mid.exists() or not str(exc).startswith(('没有识别到钢琴音符','音频内容为空')):
                            raise
                        silent=True
                        emit('音轨中没有可用的钢琴击键，继续检查画面。')
                    evidence=folder/'audio/comparison.json'
                    if evidence.is_file():
                        meta['comparison']=json.loads(evidence.read_text(encoding='utf8'))['summary']
                meta['transkun'] = MANIFEST['transkun']
                meta['ffmpeg'] = MANIFEST['ffmpeg']['version']
                gc.collect()
                done(t)
            elif mode == 'midi':
                t = stage('copy_midi','MIDI 直入，保留演奏数据，跳过音频识别。')
                shutil.copyfile(src,mid)
                done(t)
            if candidate:
                t=stage('waterfall','读取瀑布流，核对音条方向、触键与松键…')
                from waterfall.workflow import analyze,log_error
                try:
                    analyze(picture,folder,meta,scene,emit,offset)
                except Exception as exc:
                    log_error(folder,meta,emit,exc)
                    if silent and not has_sheet:
                        raise
                done(t)
            if scene:scene.samples.clear()
            if silent and not meta.get('visual_only'):
                if has_sheet:
                    read_sheet(True)
                    return complete()
                reason=meta.get('waterfall',{}).get('reason','未找到可用的瀑布流。')
                raise ValueError('视频没有可用的演奏音轨。'+reason+' 可从首页手动校准音条。')
            meta['performance'] = midi_stats(mid)
            meta['performance']['sha256'] = fingerprint(mid)
            if (visual and visual.is_file() and visual.suffix.lower() in VIDEO
                    and not cloud_music and can_overlap(device)):
                # Keep optional requests after the original score has been saved.
                # Only local video analysis may run alongside score generation.
                try:
                    from vision.assist import observe
                    from vision.cloud import VisionCloud
                    from responses import Settings
                    warm_info=dict(status='running',video=str(visual),
                                   hand_ranges_s=meta.get('scene',{}).get('hand_ranges_s',[]))
                    local=VisionCloud(warm_info,emit,Settings(enabled=False) if cloud is False else None
                                      ) if cloud is None or cloud is False else cloud
                    if not getattr(local,'active',True):
                        (folder/'vision').mkdir()
                        seconds=meta.get('audio_seconds') or meta['performance']['midi_seconds']
                        emit('同步处理谱面与画面…')
                        observation=pool.submit(prepare,'video',observe,folder,visual,device,
                                                warm_info,emit,calibration,offset,seconds,local,compare)
                except Exception:
                    # A missing optional dependency must not prevent the base edition.
                    observation=None
            t = stage('duet', f"DuET · {device.upper()} · 整理 {meta['performance']['note_ons']} 个音符的节奏与谱表…")
            work = folder / 'analysis'
            from fingering.mapping import trace_layout
            with trace_layout() as pieces:
                report = compose(mid, work, meta['title'], device, emit)
            if report.get("status") != "complete" or report.get('input_coverage') != 1.0:
                raise RuntimeError("DuET 未覆盖所有有效输入音符，请检查 analysis/report.json。")
            meta['duet'] = {"notes":report["input_notes"],"coverage":report["input_coverage"],
                            "segments":len(report["windows"]), "weights_sha256":report["weights_sha256"],
                            "cleanup":report['midi_input_cleanup']}
            if 'decoder' in report:
                meta['duet']['decoder']=report['decoder']
            if device == 'cuda':
                meta['peak_torch_MiB'] = round(torch.cuda.max_memory_allocated()/2**20, 1)
                torch.cuda.empty_cache()
            for extname in ('musicxml','mid'):
                (work/f'score.{extname}').rename(work/f'duet.{extname}')
            done(t)
            # Verify the screen against the performance before quantization
            # review. Do not read the video twice or trust an old disk report.
            optical=None
            if has_sheet and compare and mode=='media' and not meta.get('visual_only'):
                optical=read_sheet(False,defer=True)
                has_sheet=False
            t=stage('expression','匹配逐拍速度、力度、踏板、调性和声部分组…')
            try:
                from music.enhance import enhance
                meta['music']=enhance(folder,pieces,authored=mode=='midi',compare=compare,optical=optical)
                info=meta['music']
                if 'retained' in info.get('grid_review',{}):
                    emit('已按实际击键校正异常节奏，保留全部原有的音符对应关系。')
                emit(f"已对齐 {info['clock']['positions']} 个起音位置，找到 {len(info['keys'])} 个调性段。")
            except Exception as exc:
                (work/'expression-error.log').write_text(error_report(),encoding='utf8')
                meta['music']=dict(status='fallback',reason=str(exc))
                emit('精细复核未完成，保留 DuET 原始排版。'+str(exc))
                for extname in ('musicxml','mid'):
                    shutil.copyfile(work/f'duet.{extname}',folder/f'score.{extname}')
            midi_stats(folder/'score.mid')
            if optical is not None:
                from scorevideo.workflow import publish_report,log_error
                try:publish_report(folder,meta,optical)
                except Exception as exc:log_error(folder,meta,emit,exc)
                optical=None
            if pieces:
                trace=dict(midi=meta['performance']['sha256'],xml=fingerprint(folder/'score.musicxml'),
                           pieces=pieces)
                (work/'layout.json').write_text(json.dumps(trace,default=float),encoding='utf8')
            if (work/'review.json').is_file():
                review = json.loads((work/'review.json').read_text(encoding='utf8'))
                meta['review'] = review.get('counts',{})
            done(t)
        t = stage('musescore', '正在检查 MusicXML…')
        meta['score'] = render(folder,emit,include_midi=(mode=='musicxml'))
        done(t)
        if cloud_music and cloud is not False and mode!='musicxml':
            from vision.cloud import VisionCloud
            if cloud is None or cloud=='refresh':
                cloud=VisionCloud(meta,emit,refresh=cloud=='refresh')
            else:
                meta['cloud']=cloud.summary
        if (visual and mode=='media' and not meta.get('visual_only') and feedback and compare and can_overlap(device)
                and meta.get('music',{}).get('status')=='ready'):
            from music.feedback import baseline
            reference=pool.submit(prepare,'reference',baseline,folder,src)
        if visual:
            meta['vision']=info=dict(status='running',video=str(visual),
                                     hand_ranges_s=meta.get('scene',{}).get('hand_ranges_s',[]))
            t=stage('vision','无指法原稿已保存。正在检查演奏画面…')
            try:
                (folder/'vision').mkdir(exist_ok=True)
                from vision.assist import assist
                if not visual.is_file() or visual.suffix.lower() not in VIDEO:
                    raise ValueError('配对视频不存在或格式不支持。')
                observed=None
                if observation is not None:
                    try:
                        observed=observation.result()
                    finally:
                        meta['vision']=info=warm_info
                        observation=None
                # All pitch vetoes have been applied before starting the independent
                # draft export. Both renderers read the immutable original.
                submit=(lambda fn:pool.submit(prepare,'draft',fn)) if reference is not None else None
                draft_job=assist(folder,visual,pieces,device,info,emit,calibration,offset,
                           meta.get('audio_seconds') or meta['performance']['midi_seconds'],
                           cloud=cloud,compare=compare,observation=observed,
                           music=meta.get('music'),submit_draft=submit)
            except Exception as ex:
                # A video problem must not turn a finished base score into a failed job.
                draft_error=info['status']=='ready'
                info.update(status='review_only' if draft_error else 'fallback',
                            reason=str(ex) or type(ex).__name__)
                (folder/'vision/diagnostic.log').write_text(error_report(),encoding='utf8')
                emit(('已保留指法复核清单。' if draft_error else '沿用无指法原稿。')+info['reason'])
            gc.collect()
            if device=='cuda':
                meta['peak_torch_MiB']=round(torch.cuda.max_memory_allocated()/2**20,1)
                torch.cuda.empty_cache()
            done(t)
        if (mode=='media' and not meta.get('visual_only') and feedback and compare
                and meta.get('music',{}).get('status')=='ready'):
            t=stage('feedback','对照原音和制谱回放，检查是否有可验证的改进…')
            try:
                from music.feedback import refine_score
                target=reference.result() if reference is not None else None
                meta['feedback']=refine_score(folder,src,emit,reference=target)
            except Exception as ex:
                meta['feedback']=dict(status='skipped',reason=str(ex) or type(ex).__name__)
                (work/'feedback-error.log').write_text(error_report(),encoding='utf8')
                emit('保留原谱，回放自校已跳过。'+meta['feedback']['reason'])
            done(t)
        if draft_job is not None:
            info=meta['vision']
            try:
                _,info['draft']=draft_job.result()
            except Exception as ex:
                info.update(status='review_only',reason=str(ex) or type(ex).__name__)
                (folder/'vision/diagnostic.log').write_text(error_report(),encoding='utf8')
                emit('已保留指法复核清单。'+info['reason'])
        if cloud_music and cloud is not False and mode!='musicxml':
            from music.cloud import review_symbols
            review_symbols(folder,cloud)
        if has_sheet:read_sheet(False)
        return complete()
    except BaseException as exc:
        meta.update(status="failed", error=redacted(f"{type(exc).__name__}: {exc}"))
        (folder/'error.log').write_text(error_report(),encoding='utf8')
        save()
        raise
    finally:
        try:
            sheet_work.close()
        finally:
            pool.shutdown(wait=True,cancel_futures=True)


def retry_vision(previous,*,base=None,device='auto',emit=print,cloud=None,offset=None,calibration=None,
                 compare=True,_acquired=None):
    """New immutable project revision. Reuse only matching MIDI, layout and score."""
    from fingering.review import read_json,save_json
    old=Path(previous).resolve()
    original=read_json(old/'run.json')
    if not isinstance(original,dict) or not isinstance(original.get('source'),str):
        raise ValueError('任务缺少原始素材记录，请重新导入。')
    for key in ('scene','vision','origin','music'):
        if not isinstance(original.get(key),dict):original.pop(key,None)
    if original.get('sheet_only'):
        raise ValueError('本曲只有画面谱，没有可对齐的演奏击键。可开启指法后重新导入视频。')
    src=Path(original['source'])
    video=project_video(original)
    if _acquired:
        video,origin=_acquired
        original.update(source=str(video),origin=origin)
        original.pop('video_removed',None)
    elif can_fetch(original) and (original.get('video_removed') or not video.is_file()):
        with temporary_video(original['origin']['url'],emit,fetch=download,verify=original['origin']) as current:
            result=retry_vision(previous,base=base,device=device,emit=emit,cloud=cloud,
                                offset=offset,calibration=calibration,compare=compare,_acquired=current)
        mark_released(result)
        return result
    if not video.is_file() or video.suffix.lower() not in VIDEO:
        raise ValueError('找不到原始视频，请重新选择视频文件。')
    expected=original.get('video_stamp') or original.get('source_stamp')
    if not _acquired and expected:
        stamp=video.stat()
        if [stamp.st_size,stamp.st_mtime_ns]!=expected:
            raise ValueError('这份视频已更改，请勾选识别指法后重新导入。')
    mid=old/'performance.mid'
    if fingerprint(mid)!=original['performance']['sha256']:
        raise ValueError('演奏 MIDI 已改变，请重新制作乐谱。')
    base=Path(base or old.parent.parent)
    trace_path=old/'analysis/layout.json'
    if not trace_path.is_file():
        emit('旧版本项目没有谱面映射，将保留演奏 MIDI 并重新排版。')
        return process(mid,base=base,video=video,device=device,emit=emit,title=original.get('title'),
                       cloud=cloud,offset=offset,calibration=calibration,compare=compare,_origin=original.get('origin'))
    trace=read_json(trace_path)
    if trace['midi']!=fingerprint(mid) or trace['xml']!=fingerprint(old/'score.musicxml'):
        raise ValueError('原始乐谱或 MIDI 已改变。请重新生成后再核对指法。')
    start=time.perf_counter()
    folder=new_directory(src,base.resolve())
    emit(f'输出目录 {folder}')
    emit('复用已核对的演奏 MIDI、谱面映射及原稿，仅重新分析视频…')
    original.pop('reuse',None)
    original.pop('parallel_s',None)
    meta=dict(original,status='running',stage='vision',timings={},output=str(folder),
              vision=dict(status='running',video=str(video)),based_on=str(old),compare=bool(compare),fingering=True,
              requested=dict(vision=True,compare=bool(compare),waterfall=False,sheet=False,
                             feedback=False,cloud_music=False),
              started=datetime.now().astimezone().isoformat(),elapsed_s=0.)
    if meta.get('scene'):
        meta['scene']=dict(meta['scene'],video=str(video),fingers_requested=True,hands='forced',hand_ranges_s=[])
    save_json(folder/'run.json',meta)
    try:
        for d in ('analysis','vision'):
            (folder/d).mkdir()
        # A new camera alignment can veto previous pitch hypotheses.
        # Never link a new run to an optimization based on different visual evidence.
        meta.pop('feedback',None)
        if (old/'audio/comparison.json').is_file():
            (folder/'audio').mkdir()
            shutil.copyfile(old/'audio/comparison.json',folder/'audio/comparison.json')
        if (old/'waterfall').is_dir():
            from waterfall.workflow import FILES
            (folder/'waterfall').mkdir()
            for name in FILES:
                source=old/'waterfall'/name
                if source.is_file() and source.resolve().is_relative_to(old):
                    shutil.copyfile(source,folder/'waterfall'/name)
        if (old/'scorevideo').is_dir():
            from scorevideo.workflow import FILES
            (folder/'scorevideo').mkdir()
            for name in FILES:
                source=old/'scorevideo'/name
                if source.is_file() and source.resolve().is_relative_to(old):
                    shutil.copyfile(source,folder/'scorevideo'/name)
        for item in ('score.musicxml','score.mid','score.pdf','score.mscz','performance.mid',
                     'analysis/musical.json','analysis/articulation.json','analysis/duet.musicxml','analysis/duet.mid',
                     'analysis/layout.json','analysis/notes.json','analysis/report.json','analysis/review.json'):
            if (old/item).is_file():
                shutil.copyfile(old/item,folder/item)
        if (folder/'analysis/musical.json').is_file():
            from fusion.consensus import reconcile
            counts=reconcile(folder,dict(notes=[],differences=[]))
            if counts and meta.get('music'):
                meta['music'].update(counts)
        device=setup(device)
        meta['device']=device
        from vision.assist import assist
        info=meta['vision']
        try:
            assist(folder,video,trace['pieces'],device,info,emit,calibration,offset,
                   meta.get('audio_seconds') or meta['performance']['midi_seconds'],cloud=cloud,
                   compare=compare,music=meta.get('music'))
        except Exception as exc:
            info.update(status='review_only' if info['status']=='ready' else 'fallback',
                        reason=str(exc) or type(exc).__name__)
            (folder/'vision/diagnostic.log').write_text(error_report(),encoding='utf8')
            emit('已保留原稿。'+info['reason'])
        meta.update(stage='complete',status='complete')
        emit('画面分析结束，原任务已保留。')
        return folder
    except BaseException as exc:
        meta.update(status='failed',error=str(exc))
        raise
    finally:
        meta['elapsed_s']=meta['timings']['vision']=round(time.perf_counter()-start,2)
        save_json(folder/'run.json',meta)


def main():
    p = argparse.ArgumentParser(description='音乐小偷 · 音视频 / MIDI → 可编辑乐谱和 PDF')
    p.add_argument("inputs",nargs='+',help="本地音视频、MIDI、MusicXML、PDF 或 B 站单视频链接")
    p.add_argument("--reference-midi",type=Path,help="用同一编配的演奏 MIDI 校准单份 PDF 的力度和踏板")
    p.add_argument("-o","--output",type=Path,default=DATA/"output",help="结果根目录")
    p.add_argument("--device",choices=['auto','cpu','cuda'],default='auto')
    p.add_argument("--title",help="谱面标题（单个音视频或 MIDI）")
    p.add_argument("--no-vision",action="store_true",help="跳过全部画面识别，链接优先获取独立音轨")
    p.add_argument("--no-fingering",action="store_true",help="跳过手部与印刷指法，仍可读取五线谱和瀑布流")
    p.add_argument("--no-waterfall",action="store_true",help="关闭瀑布流自动识别")
    p.add_argument("--no-sheet",action="store_true",help="不读取画面中的数字五线谱")
    p.add_argument("--bar-calibration",type=Path,help="瀑布流键盘左右边界、触键线和白键范围 JSON")
    p.add_argument("--no-reuse",action="store_true",help="重新识别，保留以往版本")
    p.add_argument("--no-feedback",action="store_true",help="跳过与原音的回放对照")
    p.add_argument("--fast",action="store_true",help="仅做一次音频转录，跳过双窗口、指尖和节奏复核及回放自校")
    p.add_argument("--cloud-music",action="store_true",help="允许发送有限的匿名乐谱片段复核")
    p.add_argument("--no-cloud",action="store_true",help="本次禁用云端辅助")
    p.add_argument("--retry-vision",action="store_true",help="输入为上次结果文件夹，仅重试视频识别")
    p.add_argument("--video",type=Path,help="为单个 MIDI 或录音配对同次演奏视频")
    p.add_argument("--local-copy",type=Path,help="一次性关联这条视频链接已获授权的本地副本")
    p.add_argument("--calibration",type=Path,help="本机校准 JSON，省略时自动定位键盘")
    p.add_argument("--offset",type=float,help="画面秒数减演奏秒数，指定后在附近 0.15 秒内精对齐")
    args=p.parse_args()
    if args.reference_midi and (len(args.inputs)!=1 or args.retry_vision):
        p.error('--reference-midi 仅用于单份 PDF。')
    if args.local_copy and (len(args.inputs)!=1 or not URL.search(args.inputs[0])):
        p.error('--local-copy 仅用于单个视频链接。')
    if (args.video or args.calibration or args.bar_calibration or args.offset is not None) and (args.no_vision or len(args.inputs)!=1):
        p.error('指定视频、四角或偏移时请仅传入一个演奏文件并启用视觉。')
    if args.bar_calibration and (args.no_waterfall or args.retry_vision):
        p.error('--bar-calibration 仅用于开启瀑布流识别的新任务。')
    if args.no_fingering and args.calibration:
        p.error('--calibration 用于手部识别，音条请用 --bar-calibration。')
    if args.title and (len(args.inputs)!=1 or Path(args.inputs[0]).suffix.lower() in XML):
        p.error('--title 仅适用于单个音视频或 MIDI 文件。')
    failed=False
    for f in args.inputs:
        try:
            options=dict(base=args.output,device=args.device,calibration=args.calibration,offset=args.offset,
                         cloud=False if args.no_cloud else None,emit=lambda t:print(t,flush=True))
            if args.retry_vision:
                folder=retry_vision(f,compare=not args.fast,**options)
            else:
                bars=json.loads(args.bar_calibration.read_text(encoding='utf-8-sig')) if args.bar_calibration else None
                folder=process(f,title=args.title,reference_midi=args.reference_midi,
                               vision=not (args.no_vision or args.no_fingering),
                               waterfall=not (args.no_vision or args.no_waterfall),bar_calibration=bars,
                               sheet=not (args.no_vision or args.no_sheet),
                               video=args.video,local_copy=args.local_copy,compare=not args.fast,
                               cloud_music=args.cloud_music and not args.no_cloud,
                               feedback=not args.no_feedback and not args.fast,reuse=not args.no_reuse,**options)
            print(folder/'score.pdf',flush=True)
            if (folder/'fingering_draft.pdf').exists():
                print(folder/'fingering_draft.pdf',flush=True)
        except Exception as ex:
            print(f"处理失败 {Path(f).name if not URL.search(f) else '视频链接'} · {ex}",file=sys.stderr,flush=True)
            failed=True
    return int(failed)

if __name__=="__main__":
    raise SystemExit(main())
