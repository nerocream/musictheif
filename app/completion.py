"""Short, local explanations for requested steps missing from a completed score.

Only use the run's own options and evidence. A renderer or API exception may
contain private paths and URLs, so never use its raw text as a notification.
"""


def _record(value):
    return value if isinstance(value,dict) else {}


def _count(value):
    return value if type(value) is int and value>0 else 0


def _fingering(meta,scene,vision,sheet,compare):
    state=vision.get('status')
    count=_count(vision.get('candidates'))
    hand=_record(vision.get('mediapipe')).get('status')
    if not isinstance(hand,str):hand=None
    printed=_count(sheet.get('fingers')) if sheet.get('status') in ('ready','partial') else 0
    if state=='review_only':
        return '指法候选稿导出失败，已保留复核清单，可在「编辑与复核」中查看。'
    if state=='ready' and count:
        reason={'no_hands':'未跟踪到手部','cropped':'手部画面裁切过窄',
                'fallback':'指尖跟踪未完成'}.get(hand)
        if compare and reason:
            return f'{reason}，无法用指尖轨迹复核。已保留 {count} 处指法候选。'
        if scene.get('hand_ranges_s') or vision.get('hand_ranges_s'):
            return f'仅在部分片段检测到手部，已在这些片段标出 {count} 处指法候选。'
        return ''
    if state=='fallback':
        error=str(vision.get('reason',''))
        if any(s in error for s in ('同步','音画','对齐','匹配','时间偏移','相同时间和音高')):
            reason='画面与演奏时间未能可靠对齐'
        elif any(s in error for s in ('键盘','白键','琴键','键域','校准','88 键')):
            reason='未能可靠定位琴键'
        elif '配对视频' in error:
            reason='配对录像不可用'
        else:
            reason='演奏画面分析未完成'
    elif scene.get('hands')=='absent' or hand=='no_hands':
        reason='视频中未检测到演奏者的手'
    elif scene.get('hands')=='static':
        reason='画面中的手没有明显演奏动作'
    elif meta.get('sheet_only'):
        reason='只有画面谱，缺少可核对的演奏时间'
    elif hand=='cropped':
        reason='画面裁切过窄，无法看清手指'
    elif state=='ready' and vision.get('mapped')==0:
        reason='未能把演奏中的击键对应到谱面音符'
    elif state=='ready':
        reason='没有指法候选达到可信度要求'
    elif scene.get('status')=='fallback':
        reason='未能读取有效的演奏画面'
    else:
        reason='缺少可核对的手部画面'
    if printed:
        return f'{reason}，无法核实实际用指。已从谱面读出 {printed} 处指法候选。'
    if sheet.get('fingers_requested') and sheet.get('status') in ('ready','partial'):
        return reason+'，谱面上也未读出可靠的指法数字，因此未标注指法。'
    return reason+'，无法标注演奏指法。'


def _sheet_failure(sheet):
    error=str(sheet.get('reason',''))
    if 'MuseScore' in error or '导出' in error or 'MIDI' in error:
        return '画面谱未通过导出检查，已保留原稿。'
    if 'homr' in error:
        return '本地识谱模型未完成处理，未生成画面识谱版。'
    if any(s in error for s in ('模糊','过小','遮挡','稳定','清晰')):
        return '画面中的五线谱不够清晰或稳定，未生成画面识谱版。'
    return '未能从画面还原完整的五线谱，已保留原稿。'


def completion_notes(meta,options=None):
    """Return plain text in display order. No I/O, network or current preferences."""
    if not isinstance(meta,dict) or meta.get('status')!='complete' or meta.get('mode')=='musicxml':
        return ()
    requested=_record(meta.get('requested'))
    scene=_record(meta.get('scene'))
    vision=_record(meta.get('vision'))
    sheet=_record(meta.get('scorevideo'))
    if meta.get('mode')=='pdf':
        notes=[]
        pages=_record(sheet.get('stats')).get('skipped_pages')
        if isinstance(pages,list) and pages:
            labels=[str(_count(_record(p).get('page'))) for p in pages[:8]]
            suffix=' 等' if len(pages)>8 else ''
            notes.append('PDF 第 '+'、'.join(labels)+suffix+' 页未读到五线谱，请检查是否为封面或缺页。')
        if _count(sheet.get('skipped')):
            notes.append(f"有 {sheet['skipped']} 行未读出，请在「核对原 PDF」中查看。")
        if requested.get('vision',sheet.get('fingers_requested')) and not _count(sheet.get('fingers')):
            notes.append('未读到可靠的印刷指法，已保留无指法的乐谱。')
        if _record(sheet.get('performance')).get('status')=='skipped':
            notes.append('未能可靠配对演奏 MIDI，保留了原谱的力度和踏板。')
        playback=_record(_record(sheet.get('score')).get('playback_check'))
        if playback.get('missing') or playback.get('extra'):
            notes.append('MuseScore 回导 MIDI 的按键与写谱有差异，请核对装饰音、反复和延音线。')
        if playback.get('pedal_mismatch'):
            notes.append('MuseScore 回导的踏板段数与演奏记录不同，请核对换踏板位置。')
        if _count(_record(sheet.get('performance')).get('grace_events'))>_count(playback.get('grace_events')):
            notes.append('部分短倚音未能同步到 MuseScore 的演奏时点，请核对回放。')
        if not (sheet.get('printed_bpm') or _record(sheet.get('performance')).get('measured_bpm')):
            notes.append('未读到可靠的起始速度，将按每分钟 120 拍试听。')
        return tuple(notes)
    bars=_record(meta.get('waterfall'))
    # Older runs can have fingering=False after the early no-hands exit.
    # A retry inherits the old score but only requests another hand analysis.
    retry=bool(meta.get('based_on'))
    fingers=requested.get('vision',scene.get('fingers_requested',bool(
        vision or sheet.get('fingers_requested') or meta.get('fingering'))))
    read_sheet=requested.get('sheet',scene.get('sheet_requested',bool(sheet)))
    read_bars=requested.get('waterfall',bool(bars))
    compare=requested.get('compare',meta.get('compare',True))
    notes=[]
    if fingers:
        message=_fingering(meta,scene,vision,sheet,compare)
        if message:notes.append(message)
    elif meta.get('mode') in ('media','midi') and not (scene or vision or 'fingering' in meta or meta.get('origin')):
        # Audio/MIDI imports can reuse the same score across visual choices.
        # Explain the missing video only for the choices on this specific job.
        selected=[name for key,name in (('vision','演奏指法'),('sheet','画面五线谱'),('waterfall','瀑布流'))
                  if _record(options).get(key)]
        if selected:
            notes.append('未配对演奏录像，无法识别'+'、'.join(selected)+'。可从首页选择「配对录像」。')
    camera_cloud=_record(vision.get('cloud'))
    if fingers and camera_cloud.get('status')=='failed' and not requested.get('cloud_music'):
        notes.append('云端画面辅助调用失败，已保留本地识别结果。')
    if retry:return tuple(notes)

    score=sheet.get('status') if read_sheet else None
    roll=bars.get('status') if read_bars else None
    if score=='partial':
        skipped=_count(sheet.get('skipped'))
        notes.append(f'画面谱有 {skipped} 行未能读出，可在「核对画面谱」中查看。' if skipped else
                     '部分画面不稳定，五线谱可能缺行，请在「核对画面谱」中检查。')
    elif score=='fallback':
        notes.append(_sheet_failure(sheet))
    elif score=='ready' and not meta.get('sheet_only'):
        source='waterfall' if meta.get('visual_only') else 'audio'
        match=_record(_record(sheet.get('compared')).get(source)).get('status')
        if match=='partial':
            notes.append('画面谱仅有部分小节能对应到演奏位置，其余小节无法跳转。')
        elif match in ('mismatch','unavailable'):
            notes.append('画面谱与演奏未能可靠对齐，两个版本已分别保留。')
    if roll=='mismatch':
        notes.append('瀑布流音条与演奏未能可靠对齐，已单独保存音条 MIDI。')
    elif roll=='uncertain':
        notes.append('音条的音高或触键位置不够明确，可校准键盘和触键线后重试。')
    elif roll in ('fallback','pending'):
        notes.append('瀑布流画面分析未完成，未使用音条制谱。')
    elif roll in ('aligned','visual') and _count(bars.get('unplaced')):
        notes.append(f"有 {bars['unplaced']} 个瀑布流音条无法确定音高，已跳过。")
    if scene.get('status')=='fallback':
        missing=[k for k,use,value in (('画面五线谱',read_sheet,score),('瀑布流',read_bars,roll))
                 if use and not value]
        if missing:notes.append('视频画面预检未完成，未能识别'+'和'.join(missing)+'。')

    music=_record(meta.get('music'))
    feedback=_record(meta.get('feedback'))
    if music.get('status')=='fallback':
        notes.append('节奏与调性分析未完成，已保留原始排版。')
    timing=_record(music.get('timing_check'))
    if timing.get('status')=='unavailable':
        notes.append('回放起音核对未完成，已保留制谱结果。')
    elif timing.get('status')=='ready':
        shifted=_count(timing.get('late'))+_count(timing.get('early'))
        gaps=_count(timing.get('gap_bars'))
        pitch=_count(timing.get('pitch_bars'))
        hints=[]
        peak=timing.get('max_ms')
        if ((shifted>=3 and shifted*1000>=_count(timing.get('tracked'))*15) or
                (shifted and type(peak) in (int,float) and peak>=250)):
            hints.append(f"{shifted} 次起音偏差超过 {_count(timing.get('limit_ms'))} 毫秒")
        if gaps:hints.append(f"{gaps} 个小节可能漏掉起音")
        if pitch:hints.append(f"{pitch} 个小节可能有音高差异")
        if hints:notes.append('回放核对发现'+'，'.join(hints)+'。请在「速度、调性与疑点」中检查。')
    if compare and _record(meta.get('comparison')).get('comparison') not in (None,'ready'):
        notes.append('辅助音高模型不可用，音符复核仅使用了两次本地转录结果。')
    if requested.get('feedback',bool(feedback)) and compare:
        if meta.get('visual_only') or meta.get('sheet_only'):
            notes.append('缺少可用的演奏音轨，无法对照原音复核回放。')
        elif feedback.get('status')=='skipped':
            error=str(feedback.get('reason',''))
            if '装饰音' in error:notes.append('为避免遗漏装饰音，已跳过回放优化并保留原谱。')
            else:notes.append('回放对比未能完成，已保留原谱。')
    cloud=_record(meta.get('cloud'))
    if requested.get('cloud_music'):
        problem={'unconfigured':'尚未配置云端接口或模型','disabled':'云端接口已关闭',
                 'failed':'接口调用未成功'}.get(str(cloud.get('status')))
        if meta.get('sheet_only'):problem='本次仅从画面读取乐谱'
        if cloud.get('limit_reached') and not cloud.get('score_checks'):problem='已达到本次请求上限'
        if problem:notes.append(problem+'，未完成云端乐谱复核。')
    # Automatic scene probes are least urgent. Merge absent layers so that
    # an ordinary performance video does not generate several separate alerts.
    missing=[k for k,state in (('五线谱',score),('瀑布流音条',roll)) if state=='not_found']
    if missing:notes.append('画面中未检测到可识别的'+'或'.join(missing)+'。')
    return tuple(notes)
