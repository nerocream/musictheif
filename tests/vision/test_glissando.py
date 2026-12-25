"""Read-only check against the supplied score, its glissando and original MIDI."""
import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT=Path(__file__).resolve().parents[2]


def verify(folder,bar,expected):
    from engine import fingerprint
    from pianoplayer import Timeline
    from scoreedit import Score,Notation
    from ui.musicreview import _notes,_playback
    from glissando import _attacks,_route
    source=folder/'score.musicxml'
    files=[source,folder/'performance.mid',folder/'analysis/musical.json',folder/'analysis/articulation.json']
    before=list(map(fingerprint,files))
    data=json.loads(files[2].read_text('utf8'))
    original=json.loads(files[3].read_text('utf8'))
    lookup={n['xml_index']:n for n in original if n.get('xml_index') is not None}
    score=Score(folder)
    reader=Timeline.printed(source)
    editor=Timeline(score)
    assert reader.frames==editor.frames and reader.times==editor.times
    pairs=[(a,b,measured,hits) for a,(b,measured,hits) in reader.glissandi.items()
           if score.notes[a].bar==bar-1]
    assert len(pairs)==1
    a,b,measured,hits=pairs[0]
    assert measured and len(hits)==expected
    real=[(key,v) for t,key,v in _attacks(files[1],data['midi_sha256'])
          if lookup[a]['onset_s']-.0005<=t<=lookup[b]['onset_s']+.0005]
    assert real==[(k,v) for _,k,v in hits]
    for line in (reader,editor):
        attacks=[(t,k,f.active[k]) for t,f in zip(line.times,line.frames)
                 if line.starts[a]<=t<=line.starts[b] for k in f.attacks]
        assert [(k,v) for t,k,v in attacks]==real
        assert all(x[0]<y[0] for x,y in zip(attacks,attacks[1:]))
        assert all(line.bar_at(t)==bar-1 for t,k,v in attacks)
        for t,k,v in attacks[1:-1]:
            assert line.frames[line.frame_index(t)].active[k]==v
    for played in (False,True):
        excerpt=sorted(_notes(data,original,bar-1,played,reader.glissandi))
        assert [e[2:] for e in excerpt]==real
    variant=_playback(folder/'score.mid',data['bars'])[bar-1]
    assert [e[2:] for e in sorted(variant)]==real
    # A self-contained measured run must survive even without the sibling MIDI.
    with TemporaryDirectory(dir=ROOT/'.build') as temp:
        isolated=Path(temp)/source.name
        isolated.write_bytes(source.read_bytes())
        tree=ET.parse(isolated)
        measured_tags=[(p,e) for p in tree.iterfind('.//play')
                       for e in p.findall("other-play[@type='shipu-measured-glissando']")]
        if measured_tags:
            copied=Timeline.printed(isolated)
            assert copied.glissandi[a][1]
            assert [tuple(item) for item in copied.glissandi[a][2]]==[tuple(item) for item in hits]
            # Rapid runs elsewhere can still depend on the sibling MIDI.
            def region(line):
                return [(t,frame) for t,frame in zip(line.times,line.frames)
                        if line.starts[a]<=t<=line.starts[b]]
            assert region(copied)==region(reader)
            for p,e in measured_tags:p.remove(e)
            tree.write(isolated,encoding='utf-8',xml_declaration=True)
        # No embedded route or verified MIDI. Follow just the written line.
        unlinked=Timeline.printed(isolated)
        assert not unlinked.glissandi[a][1]
        assert unlinked.bars==reader.bars and unlinked.starts==reader.starts
        assert unlinked.duration==reader.duration
        assert [k for _,k,_ in unlinked.glissandi[a][2]]==_route(real[0][0],real[-1][0],'')
        for mark in tree.iterfind('.//glissando'):
            if mark.get('type')=='stop':mark.set('number','unused')
        assert not Timeline(Notation(tree.getroot())).glissandi
    assert before==list(map(fingerprint,files))
    print(f'PASS bar {bar}, {expected} original attacks, editor, excerpt, comparison, fallback, dangling line')


if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--app',type=Path,default=ROOT)
    ap.add_argument('--song',type=Path,required=True)
    ap.add_argument('--bar',type=int,default=97)
    ap.add_argument('--count',type=int,default=17)
    args=ap.parse_args()
    sys.path.insert(0,str(args.app.resolve()/'app'))
    verify(args.song.resolve(),args.bar,args.count)
