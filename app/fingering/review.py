"""Local persistent review data. Automatic candidates and human decisions stay separate."""
import csv
from datetime import datetime
import json
from pathlib import Path

from engine import fingerprint,publish_file

REASONS={'contact_conflict':'双手轨迹与原候选冲突','not_aligned':'画面或同步不足','ambiguous':'起音不唯一','weak_hand':'手别不确定',
         'weak_finger':'手指不确定','onset_uncertain':'起音偏差','collision':'同指冲突',
         'candidate':'候选','unmapped':'未定位到唯一谱面音符','out_of_view':'琴键在画外或画面不可用'}
VISIBILITY={'occluded':'遮挡','crossing':'交叉手','clear':'清晰','unknown':'不确定'}
KINDS={'audio_only':'仅音频或 MIDI 有音','visual_only':'仅画面有音','early_release':'画面较早松键'}
OPERATIONS={'audio_only':'删除这个音','visual_only':'补入这个音','early_release':'缩短松键'}


def pitch_name(n):
    return ('C','C♯','D','D♯','E','F','F♯','G','G♯','A','A♯','B')[n%12]+str(n//12-1)


def save_json(path,data):
    tmp=path.with_suffix(path.suffix+'.partial')
    tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    publish_file(tmp,path)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def candidates(report):
    return {str(row['input_id']):row['hand']+str(row['finger'])
            for row in report['notes'] if row.get('score') and row.get('finger')}


def load(folder):
    folder=Path(folder)
    report=read_json(folder/'vision/fingering.json')
    if (fingerprint(folder/'score.musicxml')!=report['xml_sha256'] or
            fingerprint(folder/'performance.mid')!=report['midi_sha256']):
        raise ValueError('原始乐谱或演奏 MIDI 已经改变，请重新分析以避免错位。')
    file=folder/'vision/decisions.json'
    edits=read_json(file) if file.exists() else dict(labels={},changes=[])
    return report,edits


def persist(folder,edits):
    edits['updated']=datetime.now().astimezone().isoformat()
    save_json(folder/'vision/decisions.json',edits)


def export_confirmed(folder,emit=print):
    from .writer import edition
    report,edits=load(folder)
    labels={i:v for i,v in edits['labels'].items() if v}
    path,info=edition(folder,report,labels,emit)
    save_json(path/'result.json',info)
    return path


def export_midi(folder):
    from fusion.correction import apply_changes
    from .writer import new_revision
    if (folder/'vision/fingering.json').is_file():
        report,edits=load(folder)
    else:
        report=dict(notes=read_json(folder/'analysis/articulation.json'),differences=[])
        edits=read_json(folder/'editing/decisions.json')
    if (folder/'waterfall/events.json').is_file():
        from waterfall.review import attach
        attach(folder,report,fingerprint(folder/'score.musicxml'))
    selected=set(map(str,edits['changes']))
    if not selected:
        raise ValueError('尚未确认任何音符改动。')
    out=new_revision(folder,'assisted')
    dest=out/'performance_assisted.mid'
    apply_changes(folder/'performance.mid',dest,report,selected)
    save_json(out/'changes.json',[e for e in report['differences'] if str(e['id']) in selected])
    return dest


def save_tables(folder,report):
    save_json(folder/'fingering.json',report)
    with (folder/'review.csv').open('w',encoding='utf-8-sig',newline='') as f:
        out=csv.writer(f)
        out.writerow(['编号','视频秒','演奏秒','音名','小节','谱表','手别候选','指法候选','PianoLite 手指分值','起音差毫秒','证据','状态','画面辅助','指尖复核','支持帧数'])
        for r in report['notes']:
            spot=r.get('score') or {}
            out.writerow([r['input_id'],r['video_s'],round(r['onset_s'],4),pitch_name(r['midi']),
                          spot.get('bar'),spot.get('staff'),r['hand'],r['finger'],
                          (r['evidence'] or {}).get('finger_prob'),r['residual_ms'],
                          {'matched':'独立匹配','guided':'按演奏时间查询','none':'无'}[r['source']],
                          REASONS.get(r['reason'],'待复核'),VISIBILITY.get(r.get('cloud_visibility'),''),
                          {'added':'补充候选','confirmed':'指尖吻合','conflict':'冲突留空'}.get((r.get('contact') or {}).get('action'),''),
                          (r.get('contact') or {}).get('votes')])
    with (folder/'differences.csv').open('w',encoding='utf-8-sig',newline='') as f:
        out=csv.writer(f)
        out.writerow(['复核编号','类别','视频秒','演奏秒','音名','小节','输入编号','松键秒','提前松键候选秒'])
        for e in report['differences']:
            out.writerow([e['id'],KINDS[e['kind']],e['video_s'],round(e['onset_s'],4),
                          pitch_name(e['midi']),(e['score'] or {}).get('bar'),e['input_id'],
                          round(e['offset_s'],4),e.get('proposed_end')])
