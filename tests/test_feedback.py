"""Re-render an isolated fixture, inject an incorrect edit and verify rollback and reuse."""
import argparse
from collections import defaultdict
from pathlib import Path
import os
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
if __name__=='__main__':
    sys.path.insert(0,str(ROOT/'app'))


def attacks(path):
    import mido
    out=defaultdict(list)
    t=0.
    for msg in mido.MidiFile(path):
        t+=msg.time
        if msg.type=='note_on' and msg.velocity:
            out[msg.note].append(t)
    return out


def verify(reference,candidate):
    a,b=attacks(reference),attacks(candidate)
    assert set(a)==set(b)
    assert all(len(v)==len(b[p]) for p,v in a.items())
    errors=[abs(t-u) for p in a for t,u in zip(a[p],b[p])]
    assert max(errors)<.05,(len(errors),max(errors))
    print(f'PASS {len(errors)} exact pitches within 50 ms, worst onset {max(errors)*1000:.1f} ms')


def check(orig,root):
    from engine import fingerprint
    from music import feedback
    from fingering.review import read_json
    from scoreedit import Score
    src=ROOT/'tests/春日小练习.wav'
    target=ROOT/'tests/春日小练习.mid'
    folder=root/'copy'
    shutil.copytree(orig,folder,ignore=shutil.ignore_patterns('feedback','feedback.json','decisions.json'))
    protected={p:fingerprint(p) for p in [src,folder/'performance.mid',*folder.glob('score.*')]}
    propose=feedback.note_proposals
    def inject(plan,events,state):
        good=propose(plan,events,state)
        assert len(good)>=3
        n=next(r for r in events if r['midi']==81 and 2.4<r['onset_s']<2.6)
        return good+[dict(kind='remove',uid=n['xml_index'],bar=n['bar'],pitch=n['midi'],
                      time=n['onset_s'],issue=-1,gap=1.)]
    with patch.object(feedback,'note_proposals',inject):
        summary=feedback.refine_score(folder,src)
    report=read_json(folder/'analysis/feedback.json')
    first,second=report['trials'][:2]
    assert not first['accepted'] and first.get('reason') and not first['local'][-1]['improved']
    assert second['accepted'] and second['attempted']==first['attempted']-1
    assert all(e.get('issue')!=-1 for e in report['accepted'])
    assert summary['improvement_pct']>0 and summary['changes'].get('remove')==3
    print('PASS rejected a true note deletion and re-rendered the retained subset')
    verify(target,folder/'feedback/score.mid')
    model=Score(folder)
    model.apply_feedback()
    assert model.modified and model.travel() and not model.modified
    assert model.travel(True) and Score(folder).apply_feedback(preview=True)==(0,[])
    assert all(fingerprint(p)==value for p,value in protected.items())
    assert not list(root.glob('feedback-*'))
    print('PASS undo, redo, automatic cleanup and source immutability')
    improved=folder/'feedback/score.musicxml'
    improved.write_bytes(improved.read_bytes()+b' ')
    try:
        model.apply_feedback()
    except ValueError as ex:
        assert '匹配' in str(ex)
    else:
        raise AssertionError('Accepted a changed edition')
    print('PASS changed edition correctly rejected')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('job',type=Path,help='Completed 春日小练习.wav task')
    args=parser.parse_args()
    with TemporaryDirectory(dir=ROOT/'.build') as td:
        os.environ.update(SHIPU_JOB_TEMP=td,PIANOSCORE_DATA=td)
        check(args.job.resolve(),Path(td))
