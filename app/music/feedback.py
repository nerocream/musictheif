"""Closed-loop score refinement. Only a re-rendered, measurably better copy may be published."""
from collections import Counter,defaultdict
from pathlib import Path
import os
from tempfile import TemporaryDirectory
import shutil
import zipfile
import xml.etree.ElementTree as ET

import mido
import numpy as np

from engine import executable,fingerprint
from engrave import convert,musicxml_info
from fingering.review import read_json,save_json
from scoreedit import Score,Notation
from .acoustics import Alignment,Comparison,Features,FPS

MAX_TRIALS=3


def _check_inputs(folder,plan):
    """Never apply reviewed changes to a different performance, score or playback."""
    for name,key in (('score.musicxml','xml_sha256'),('performance.mid','midi_sha256'),
                     ('score.mid','playback_sha256')):
        if key=='playback_sha256' and key not in plan:continue  # Earlier project format.
        if fingerprint(folder/name)!=plan[key]:
            raise ValueError('原谱、演奏或试听 MIDI 已改变，跳过回放自校。')


def note_proposals(plan,events,state):
    out=[]
    # Never create guesses from the acoustic residual alone. Only previously
    # audited attacks can enter the loop, and matched video vetoes a deletion.
    for item in plan['issues']:
        edit=item.get('edit')
        if not edit or edit.get('manual_only') or edit['kind'] not in ('audio_only','visual_only'):
            continue
        p,t=edit['midi'],edit['onset_s']
        gap=state.spectral_gap(t,t+.16,p)
        if edit['kind']=='audio_only':
            if item.get('source')!='octave' and item.get('priority')!=3:
                continue
            uid=item.get('xml_index')
            if uid is None or gap<.063:
                continue
            action=dict(kind='remove',uid=uid)
        else:
            if gap>-.055:
                continue
            possible=[r for r in events if 'xml_index' in r and r['bar']==item['bar']
                      and abs(r['onset_s']-t)<.045 and abs(r['midi']-p)<=14]
            if not possible or any(n['midi']==p for n in possible):
                continue
            anchor=min(possible,key=lambda n:(abs(n['midi']-p),abs(n['onset_s']-t)))
            if abs(t-anchor.get('written_start_s',t))>.07:
                continue
            action=dict(kind='add',uid=anchor['xml_index'],velocity=int(edit['velocity']))
        action.update(bar=item['bar'],time=round(t,6),pitch=p,gap=round(gap,5),issue=item['id'])
        out.append(action)
    return sorted(out,key=lambda a:-abs(a['gap']))[:24]


def _eligible(folder,actions):
    """Ignore ambiguous ties, duplicated pitches and competing edits on one chord."""
    if not actions:
        return []
    doc=Notation(ET.parse(folder/'score.musicxml').getroot())
    notes={n.uid:n for group in doc.by_bar for n in group}
    valid=[]
    taken=set()
    for change in actions:
        n=notes.get(change['uid'])
        if (not n or n.rest or not n.length or n.tied_in or n.tied_out or
                n.elem.find('grace') is not None or n.anchor in taken or
                doc.contexts[n.bar].number!=str(change['bar'])):
            continue
        group=[r for r in doc.by_bar[n.bar] if r.anchor==n.anchor]
        if any(any(p.elem.find('notations/'+k) is not None for k in
                   ('glissando','slide','ornaments','arpeggiate','fermata'))
               or 'attack' in p.elem.attrib or 'release' in p.elem.attrib for p in group):
            continue
        if change['kind']=='release':
            if (len(group)!=1 or n.midi!=change['pitch'] or 'id' in n.elem.attrib
                    or n.elem.find('notations/articulations') is not None
                    or sum(p.staff==n.staff and p.midi==n.midi for p in doc.by_bar[n.bar])!=1):
                continue
            ctx=doc.contexts[n.bar]
            if any(n.start<tick<n.start+n.length for tick,_,_ in ctx.clock):continue
        elif change['kind']=='remove':
            if n.midi!=change['pitch'] or (n.uid==n.anchor and any(p.length!=n.length for p in group)):
                continue
        elif (len(group)>=5 or not 21<=change['pitch']<=108 or
              any(p.start==n.start and p.midi==change['pitch'] for p in doc.by_bar[n.bar])):
            continue
        taken.add(n.anchor)
        valid.append(change)
    return valid


def release_proposals(plan,events,state,actions,*,pedals=()):
    """Test an observed earlier key-up, never infer a release from quiet alone."""
    from bisect import bisect_left
    by_id={e['input_id']:e for e in events}
    by_pitch=defaultdict(list)
    for e in events:by_pitch[e['midi']].append((e['onset_s'],e['pedal_end_s']))
    for spans in by_pitch.values():spans.sort()
    options=[]
    for issue in plan['issues']:
        edit=issue.get('edit') or {}
        if edit.get('kind')!='early_release' or edit.get('manual_only'):continue
        e=by_id.get(edit['input_id'])
        if (not e or e.get('xml_index') is None or e['midi']!=edit['midi']
                or e['pedal_end_s']-e['key_up_s']>.025 or e['bar']!=issue['bar']):continue
        a,b=e['written_start_s'],e['written_end_s']
        t=edit['proposed_end']
        if (not .105<=t-a or not .15<=b-t<=1.2 or not .31<=(t-a)/(b-a)<=.87
                or abs(e['onset_s']-a)>.065 or e['key_up_s']-t<.15
                or any(abs(o['time']-t)<.45 for o in actions)):continue
        # A pedal that lifts before the *original* note-off can still mask
        # the proposed shorter note. Check the entire disputed interval.
        if any(down<b and up>t-.04 for down,up in pedals):continue
        same=by_pitch[e['midi']]
        j=bisect_left(same,(e['onset_s'],))
        if ((j and same[j-1][1]>e['onset_s']+.005)
                or (j+1<len(same) and same[j+1][0]<b+.06)):continue
        stop=min(b-.015,t+.38)
        gap=state.spectral_gap(t+.045,stop,e['midi'])
        if gap<.052 or state.spectral_gap(a,min(t,a+.12),e['midi'])>=gap*.75:continue
        options.append(dict(kind='release',uid=e['xml_index'],pitch=e['midi'],bar=e['bar'],
                            issue=issue['id'],time=t,end=stop,ratio=round((t-a)/(b-a),6),
                            advance_ms=round((b-t)*1000),gap=round(gap,6)))
    return sorted(options,key=lambda a:-a['gap'])[:8]


def dynamics_proposals(plan,events,state,used):
    """Try small phrase-local gain corrections. Keep note onsets, spelling and rhythm fixed."""
    options=[]
    by_bar=defaultdict(list)
    for a in events:
        if a.get('xml_index') is not None and a.get('velocity') is not None:
            by_bar[a.get('bar')].append(a['xml_index'])
    for i,b in enumerate(plan['bars']):
        start=b['start_s']
        end=plan['bars'][i+1]['start_s'] if i+1<len(plan['bars']) else start+60*b['length']/b['bpm']
        if any(start-.28<a['time']<end+.28 or a['bar']==b['bar'] for a in used):
            continue
        sl=state.region(start,end)
        valid=state.active[sl]
        if valid.sum()<45:
            continue
        x=state.reference.loudness[state.sync.original[sl]][valid]
        y=state.synth.loudness[state.sync.rendered[sl]][valid]
        signed=np.log((x+.09)/(y+.09))
        contrast=float(np.median(signed))
        if abs(contrast)<.19 or np.mean(signed*np.sign(contrast)>0)<.75:
            continue
        uids=by_bar[b['bar']]
        if len(uids)<2:
            continue
        change=round(float(np.clip(np.exp(contrast*.39),.88,1.12)),4)
        options.append(dict(kind='dynamics',bar=b['bar'],time=start,end=round(end,6),
                            gain=change,uids=uids,contrast=round(contrast,4)))
    return sorted(options,key=lambda a:-abs(a['contrast']))[:min(16,1+len(plan['bars'])//6)]


def _candidate(folder,dest,actions):
    dest.mkdir()
    shutil.copyfile(folder/'score.musicxml',dest/'score.musicxml')
    doc=Score(dest)
    added=[]
    for change in actions:
        if change['kind'] in ('dynamics','release'):
            continue
        n=doc.notes.get(change['uid'])
        if n is None or n.rest or n.tied_in or n.elem.find('grace') is not None:
            raise ValueError('对应音符是装饰音、休止符或连音延续。')
        if change['kind']=='remove':
            if n.midi!=change['pitch'] or n.tied_out:
                raise ValueError('候选音符不再匹配。')
            doc.delete(n.uid)
        else:
            if n.tied_out or len(doc.groups[n.anchor])>=5:
                raise ValueError('不自动改动延音和满手和弦。')
            new_id=doc.insert(n.uid,change['pitch'])
            added.append((new_id,change['velocity']))
    for uid,velocity in added:
        doc.notes[uid].elem.set('dynamics',str(round(velocity*100/90,2)))
    for change in actions:
        if change['kind']=='release':
            from .strikes import RELEASE
            n=doc.notes[change['uid']]
            if (n.midi!=change['pitch'] or n.tied_in or n.tied_out or not n.length
                    or len(doc.groups[n.anchor])!=1 or not .30<=change['ratio']<=.88):
                raise ValueError('松键时长与原谱不再匹配。')
            n.elem.set('id',RELEASE+str(n.uid))
            n.elem.set('release',str(round(n.length*(change['ratio']-1),6)))
            continue
        if change['kind']!='dynamics':
            continue
        for uid in change['uids']:
            n=doc.notes.get(uid)
            if n is None or n.rest:
                continue
            v=float(n.elem.get('dynamics','71.11'))*.9
            updated=max(1,min(127,round(v)+max(-9,min(9,round(v*(change['gain']-1))))))
            n.elem.set('dynamics',str(round(updated*100/90,2)))
    doc.write(dest/'candidate.musicxml')
    (dest/'candidate.musicxml').replace(dest/'score.musicxml')
    return doc


def _evaluate(folder,temp,ref,sync,existing,proposals):
    doc=_candidate(folder,temp,existing+proposals)
    if sync.renderer=='piano':
        from pianoplayer import Timeline
        # Keep stable note IDs and the same verified performance for ornaments.
        # Never switch playback engines between the baseline and a trial.
        obs=Features.from_player(Timeline(doc,folder/'score.musicxml'))
        return doc,Comparison.measure(ref,obs,sync)
    tool=executable('musescore')
    project=temp/'score.mscz'
    xml=temp/'score.musicxml'
    log=temp/'musescore.log'
    convert(tool,xml,project,log)
    convert(tool,project,temp/'score.wav',log)
    obs=Features.read(temp/'score.wav')
    return doc,Comparison.measure(ref,obs,sync)


def decision(old,new,actions):
    """Require local improvement at each edited note, plus independent whole-score guards."""
    local=[]
    retained=[]
    for change in actions:
        t=change['time']
        if change['kind']=='dynamics':
            a,b=t,change['end']
            band=True
        elif change['kind']=='release':
            a,b=t+.04,change['end']
            before=old.spectral_gap(a,b,change['pitch'])
            after=new.spectral_gap(a,b,change['pitch'])
            band=(before>.035 and abs(after)<before*.85 and before-abs(after)>.009
                  and new.local(t-.15,t)<=old.local(t-.15,t)+.002)
        else:
            a,b=t-.06,t+.32
            before=old.spectral_gap(t,t+.16,change['pitch'])
            after=new.spectral_gap(t,t+.16,change['pitch'])
            band=abs(after)<abs(before)*.92 and abs(before)-abs(after)>.008
        first,second=old.local(a,b),new.local(a,b)
        vote=bool(band and first-second>max(.00035,first*.006))
        local.append(dict(bar=change['bar'],time=t,kind=change['kind'],before=round(first,6),
                          after=round(second,6),improved=vote))
        if vote:
            retained.append(change)
    x,y=old.stats(),new.stats()
    good=(y['error']<x['error']-max(.000001,x['error']*.00002) and
          y['pitch']<=x['pitch']*1.003+.00001 and
          y['onset']<=x['onset']*1.015+.00001 and
          y['volume']<=x['volume']*1.012+.00001)
    # Check quiet tails separately; global note metrics only cover active audio.
    if y.get('quiet',0)>x.get('quiet',0)*1.025+.0006:good=False
    if y.get('active_error',0)>x.get('active_error',0)*1.001+.00001:good=False
    # Overlapping short and long windows catch a bad chord hidden by a good
    # phrase, including one that straddles a three-second window boundary.
    length=len(old.error)
    if len(new.error)!=length or not length:
        return False,[],local,'两版的有效对照片段不一致'
    delta=np.r_[0.,np.cumsum(new.error-old.error,dtype=float)]
    bad=[]
    for span,limit in ((3*FPS,.003),(FPS//2,.013)):
        width=min(length,span)
        starts=np.unique(np.r_[np.arange(0,length-width+1,max(1,width//3)),length-width])
        risk=starts[(delta[starts+width]-delta[starts])/width>limit]
        bad.extend((int(i),int(i)+width) for i in risk)
    regressions=len(bad)
    if bad and hasattr(old,'region'):
        def overlaps(change):
            t=change['time']
            sl=old.region(t-.08,change.get('end',t+.35))
            return any(a<sl.stop and b>sl.start for a,b in bad)
        retained=[c for c in retained if not overlaps(c)]
    reasons=[]
    rejected=sum(not row['improved'] for row in local)
    if rejected:
        reasons.append(f'{rejected} 处局部改善不足')
    if not good:
        reasons.append('全曲改善不足或单项误差上升过多')
    if regressions:
        reasons.append(f'{regressions} 个片段出现明显退步')
    if reasons and len(retained)==len(actions)>1:
        # Retry a smaller independent subset only within the existing budget.
        ranked=sorted(zip(local,actions),key=lambda pair:pair[0]['after']-pair[0]['before'])
        retained=[change for _,change in ranked[:len(actions)//2]]
    return not reasons,retained,local,'，'.join(reasons)


def _midi(folder,doc,plan,target,*,edits=None,actions=()):
    """Edit only reviewed press/release pairs, never rewrite other MIDI events."""
    if edits is None:
        from .scoremidi import PlaybackEdits,write_notation
        if not actions and 'summary' not in plan:
            return write_notation(doc,plan,folder/'score.mid',target)
        edits=PlaybackEdits.from_project(folder,plan)
    return edits.write(doc,actions,target)


def _publish(folder,tmp,doc,plan,report,edits=None):
    from pypdf import PdfReader
    if (tmp/'score.mscz').is_file():
        convert(executable('musescore'),tmp/'score.mscz',tmp/'score.pdf',tmp/'musescore.log')
    else:
        from engrave import render
        render(tmp,emit=lambda _:None)
    info=musicxml_info(tmp/'score.musicxml')
    pdf=PdfReader(str(tmp/'score.pdf'))
    if not pdf.pages or any(p.get_contents() is None or not p.get_contents().get_data() for p in pdf.pages):
        raise ValueError('优化版 PDF 页面不完整。')
    info['pdf_pages']=len(pdf.pages)
    with zipfile.ZipFile(tmp/'score.mscz') as z:
        xml=ET.fromstring(z.read(next(x for x in z.namelist() if x.endswith('.mscx'))))
        if z.testzip() or not xml.findall('.//Note'):
            raise ValueError('优化版工程校验失败。')
        info['project_staves']=len(xml.findall('./Score/Staff'))
        info['project_bars']=len(xml.findall('./Score/Staff')[0].findall('Measure'))
        if info['project_bars']!=info['bars']:
            raise ValueError('优化后小节数不一致。')
    count=_midi(folder,doc,plan,tmp/'score.mid',edits=edits,actions=report['accepted'])
    expected=plan['summary']['playback']['attacks']+sum(
            {'remove':-1,'add':1,'dynamics':0,'release':0}[a['kind']] for a in report['accepted'])
    if count!=expected:
        raise ValueError('优化版有未经复核的音符数变化。')
    report.update(score=info,note_ids=[n.uid for notes in doc.by_bar for n in notes],
                  base_midi=plan['midi_sha256'],base_playback=plan['playback_sha256'],
                  playback_sha256=fingerprint(tmp/'score.mid'),
                  sha256=fingerprint(tmp/'score.musicxml'),attacks=count)
    dest=folder/'feedback'
    if dest.exists():
        raise FileExistsError('已有回放优化版，未覆盖已有修改。')
    # A failed copy must never expose a partial edition in the reader.
    with TemporaryDirectory(prefix='feedback-export-',dir=folder) as td:
        staged=Path(td)/'feedback'
        staged.mkdir()
        for ext in ('musicxml','mid','mscz','pdf'):
            shutil.copyfile(tmp/('score.'+ext),staged/('score.'+ext))
        save_json(staged/'result.json',report)
        _check_inputs(folder,plan)
        staged.rename(dest)


def baseline(folder,source):
    """Prepare the immutable reference while video analysis is still running."""
    from concurrent.futures import ThreadPoolExecutor
    origin=read_json(folder/'analysis/musical.json')['clock']['origin_s']
    with TemporaryDirectory(prefix='feedback-',dir=os.environ.get('SHIPU_JOB_TEMP') or None) as td:
        tmp=Path(td)
        with ThreadPoolExecutor(1,thread_name_prefix='reference') as pool:
            reference=pool.submit(Features.read,source)
            from pianoplayer import Timeline
            try:
                synth=Features.from_player(Timeline.printed(folder/'score.musicxml'))
                renderer='piano'
            except (OSError,ValueError,RuntimeError,AttributeError):
                convert(executable('musescore'),folder/'score.mscz',tmp/'original.wav',tmp/'render.log')
                synth=Features.read(tmp/'original.wav')
                renderer='musescore'
            ref=reference.result()
        duration=mido.MidiFile(folder/'score.mid').length
        sync=Alignment.estimate(ref,synth,origin,duration)
        sync.renderer=renderer
        return Comparison.measure(ref,synth,sync)


def refine_score(folder,source,emit=print,*,reference=None):
    from .scoremidi import PlaybackEdits
    folder=Path(folder)
    plan=read_json(folder/'analysis/musical.json')
    if 'playback_sha256' not in plan:plan['playback_sha256']=fingerprint(folder/'score.mid')
    _check_inputs(folder,plan)
    events=read_json(folder/'analysis/articulation.json')
    edits=PlaybackEdits.from_project(folder,plan)
    report=dict(schema=1,status='unchanged',trials=[],accepted=[],base_xml=plan['xml_sha256'])
    if reference is None:
        emit('回放自校 · 正在渲染原谱并和原音轨逐段对齐…')
        state=baseline(folder,source)
    else:
        state=reference
    ref,sync=state.reference,state.sync
    with TemporaryDirectory(prefix='feedback-',dir=os.environ.get('SHIPU_JOB_TEMP') or None) as td:
        tmp=Path(td)
        report.update(lag_s=sync.lag_s,onset_correlation=sync.strength,before=state.stats(),
                      renderer=sync.renderer)
        best=None
        accepted=report['accepted']
        candidates=note_proposals(plan,events,state)
        if sync.renderer=='piano' and any((r.get('edit') or {}).get('kind')=='early_release' for r in plan['issues']):
            from .review import _pedals
            candidates+=release_proposals(plan,events,state,candidates,
                                          pedals=_pedals(mido.MidiFile(folder/'performance.mid')))
        actions=_eligible(folder,candidates)
        actions=edits.eligible(actions)
        stage='notes'
        for attempt in range(1,MAX_TRIALS+1):
            if not actions and stage=='notes':
                stage='dynamics'
                actions=dynamics_proposals(plan,events,state,accepted)
                actions=edits.eligible(actions)
            if not actions:
                break
            what='音符' if stage=='notes' else '力度'
            emit(f'回放自校 · 第 {attempt} 轮 · 重放 {len(actions)} 处{what}调整…')
            dest=tmp/f'trial-{attempt}'
            log=dict(round=attempt,stage=stage,attempted=len(actions))
            report['trials'].append(log)
            try:
                doc,candidate=_evaluate(folder,dest,ref,sync,accepted,actions)
            except (ValueError,RuntimeError) as exc:
                log.update(accepted=False,reason=str(exc)[:240])
                actions=[]
                continue
            ok,retained,local,reason=decision(state,candidate,actions)
            log.update(accepted=ok,measured=candidate.stats(),local=local)
            if ok:
                best=(dest,doc)
                state=candidate
                accepted.extend(actions)
                emit('局部和全曲误差均有改善，保留本轮候选。')
                actions=[]
            else:
                log['reason']=reason
                emit(reason+'，回退到上一个版本。')
                actions=retained if len(retained)<len(actions) else []
        _check_inputs(folder,plan)
        report['after']=state.stats()
        report['improvement_pct']=round(100*(1-report['after']['error']/max(.000001,report['before']['error'])),3) if best else 0.
        if best:
            report['status']='improved'
            _publish(folder,*best,plan,report,edits)
    save_json(folder/'analysis/feedback.json',report)
    summary={k:report[k] for k in ('status','before','after','improvement_pct','onset_correlation','renderer')}
    summary.update(rounds=len(report['trials']),changes=dict(Counter(a['kind'] for a in report['accepted'])))
    emit('回放自校 · 已保留独立的优化副本。' if best else '回放自校 · 没有足够改善，保留原稿。')
    return summary
