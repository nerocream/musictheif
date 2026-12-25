"""Compare saved editions with PianoVAM's *manual* Fingering_GT subset and round-trip them."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path
import sys
import tempfile
import xml.etree.ElementTree as ET

import numpy as np
import mir_eval

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'app'))
from engine import fingerprint,executable
from engrave import convert
from fingering.mapping import pitch,continuation
from fingering.review import load,read_json,candidates


def compare(reference,rows):
    def note_data(items):
        intervals=np.array([(r['onset_s'],r['offset_s']) for r in items])
        freqs=np.array([440*2**((r['midi']-69)/12) for r in items])
        return intervals,freqs
    return mir_eval.transcription.match_notes(*note_data(reference),*note_data(rows),
                                              onset_tolerance=.050,offset_ratio=None)


def marks(src):
    # Check both measure/staff/pitch and order of repeated attacks within each.
    seen=Counter()
    values=[]
    for bar in ET.parse(src).getroot().findall('./part/measure'):
        for n in bar.findall('note[pitch]'):
            if n.find('grace') is not None or continuation(n):
                assert n.find('.//fingering') is None
                continue
            pos=(bar.get('number'),n.findtext('staff','1'),pitch(n))
            seen[pos]+=1
            for finger in n.findall('./notations/technical/fingering'):
                values.append((*pos,seen[pos],finger.text))
    return sorted(values)


def round_trip(edition):
    first=marks(edition.with_suffix('.musicxml'))
    with tempfile.TemporaryDirectory(dir=ROOT/'tests/vision') as tmp:
        result=Path(tmp)/'roundtrip.musicxml'
        convert(executable('musescore'),edition.with_suffix('.mscz'),result,Path('NUL'))
        back=marks(result)
        if first!=back:
            print('Changed marks', sorted((Counter(first)-Counter(back)).items())[:8],
                  sorted((Counter(back)-Counter(first)).items())[:8])
            raise AssertionError('MuseScore changed finger placement')
    return len(first)


def evaluate(folder,roundtrip=True,truth_dir=None):
    folder=Path(folder).resolve()
    run=read_json(folder/'run.json')
    assert run['status']=='complete'
    fallback=run['vision']['status']=='fallback'
    if fallback:
        # A refusal to label must stay in the denominator even without a draft.
        assert truth_dir is not None and run['mode']=='media'
        ref_file=Path(run['source']).with_suffix('.tsv')
    else:
        assert run['vision']['status']=='ready'
        data,_=load(folder)
        rows=data['notes']
        ref_file=Path(data['video']).with_suffix('.tsv')
    if truth_dir is not None:
        ref_file=Path(truth_dir)/ref_file.name
    with ref_file.open(encoding='utf-8-sig') as fp:
        gt=[dict(onset_s=float(n['onset']),offset_s=float(n['key_offset']),midi=int(n['note']),
                 hand=n['hand'],finger=int(n['finger'])) for n in csv.DictReader(fp,delimiter='\t')]
    assert gt and all(n['hand'] in ('L','R') and 1<=n['finger']<=5 for n in gt)
    if fallback:
        from fusion.matching import performance
        rows=performance(folder/'performance.mid')
        assert not marks(folder/'score.musicxml') and not (folder/'fingering_draft.musicxml').exists()
        base=round_trip(folder/'score') if roundtrip else None
        assert base in (None,0)
        return dict(folder=str(folder.relative_to(ROOT)),video=ref_file.stem,status='fallback',
                    ref=len(gt),matched=len(compare(gt,rows)),notes=len(rows),draft=0,round_trip=base,
                    hand_labels=0,hand_correct=0,finger_labels=0,finger_correct=0,
                    written_labels=0,written_correct=0)
    if run['mode']=='midi':
        assert fingerprint(Path(run['source']))==fingerprint(folder/'performance.mid')
    if truth_dir is None:assert len(gt)==150
    assert len(rows)==run['duet']['notes']
    pairs=compare(gt,rows)
    linked=[(gt[i],rows[j]) for i,j in pairs]
    hands=[(a,b) for a,b in linked if b['hand']]
    fingers=[(a,b) for a,b in linked if b['finger']]
    written=[(a,b) for a,b in fingers if b.get('score')]
    high=len(candidates(data))
    assert not marks(folder/'score.musicxml')
    xml=folder/'fingering_draft.musicxml'
    notes=ET.parse(xml).getroot().findall('./part/measure/note')
    assert len(marks(xml))==high==run['vision']['draft']['fingerings']
    for n in rows:
        if not n['score']: continue
        note=notes[n['score']['xml_index']]
        assert pitch(note)==n['midi'] and not continuation(note)
        expected=str(n['finger']) if n['finger'] else None
        assert note.findtext('./notations/technical/fingering')==expected
    n_rt=round_trip(xml) if roundtrip else None
    return dict(folder=str(folder.relative_to(ROOT)),video=ref_file.stem,status='ready',
                written_labels=len(written),
                written_correct=sum((a['hand'],a['finger'])==(b['hand'],b['finger']) for a,b in written),
                audio=run['mode'],elapsed_s=run['elapsed_s'],peak_mib=run['peak_torch_MiB'],
                notes=len(rows),locations=run['vision']['mapped'],draft=high,round_trip=n_rt,
                ref=len(gt),matched=len(linked),
                hand_labels=len(hands),hand_correct=sum(a['hand']==b['hand'] for a,b in hands),
                finger_labels=len(fingers),
                finger_correct=sum((a['hand'],a['finger'])==(b['hand'],b['finger']) for a,b in fingers))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('folders',nargs='+',type=Path)
    parser.add_argument('--out',type=Path)
    parser.add_argument('--truth',type=Path,help='PianoVAM Fingering_GT directory with <clip>.tsv files')
    args=parser.parse_args()
    results=[]
    for item in args.folders:
        row=evaluate(item,truth_dir=args.truth)
        print(row,flush=True)
        results.append(row)
    total,labels,correct=(sum(r[k] for r in results) for k in ('ref','written_labels','written_correct'))
    print(f'Written labels {labels}/{total} ({labels/total:.2%}), correct {correct}, errors {labels-correct}')
    if args.out:
        args.out.write_text(json.dumps(results,ensure_ascii=False,indent=2),encoding='utf8')
