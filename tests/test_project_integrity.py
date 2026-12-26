"""Offline regression tests for score editing, import and export failure handling."""
import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import mido

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
sys.path.insert(1,str(ROOT/'tests/vision'))
from test_ornaments import token
import engrave
from fingering.review import save_tables
from music.scoremidi import PlaybackEdits
from music.expression import _ornament_layout
from scoreedit import Notation,Score
from scorevideo import printing
from ui.library import projects,origin_of,date_of


def source(notes):
    root=ET.Element('score-partwise')
    bar=ET.SubElement(ET.SubElement(root,'part'),'measure',number='1')
    attrs=ET.SubElement(bar,'attributes')
    ET.SubElement(attrs,'divisions').text='24'
    meter=ET.SubElement(attrs,'time')
    ET.SubElement(meter,'beats').text='4'
    ET.SubElement(meter,'beat-type').text='4'
    bar.extend(notes)
    return root


class Scratch(unittest.TestCase):
    def setUp(self):
        folder=TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp=Path(folder.name)
        self.xml=self.tmp/'score.musicxml'
        ET.ElementTree(source([token()])).write(self.xml,encoding='utf-8')


class Library(Scratch):
    def test_null_dates_and_previous_flag_types(self):
        win=Obj(prefs={'imports':None},jobs=Obj(output=self.tmp))
        for index,fields in enumerate((
                dict(title='sample',started='2026-12-01T12:00:00',source='demo.mid',mode='midi'),
                dict(started=None,waterfall=True,origin={'site':[],'url':{}},scorevideo=True,mode={}),
                dict(title=[],started=17,source=None,feedback='ready',visual_only=True))):
            base=self.tmp/'entry'/str(index)
            base.mkdir(parents=True)
            (base/'score.pdf').touch()
            (base/'run.json').write_text(json.dumps(dict(score=dict(bars=2),**fields)),'utf8')
        rows=projects(win)
        self.assertEqual(rows,projects(win))
        self.assertEqual(len(rows),3)
        self.assertEqual(rows[0][1]['title'],'sample')
        self.assertEqual([date_of(r) for _,r in rows],['2026-12-01 12:00','',''])
        for _,r in rows:
            self.assertIsInstance(origin_of(r),str)
            self.assertIsInstance(r.get('source',''),str)
            self.assertIsInstance(r.get('title',''),str)

    def test_unknown_and_invisible_finger_reasons(self):
        row=dict(input_id=0,video_s=0,onset_s=0,midi=64,hand=None,finger=None,
                 evidence={},residual_ms=None,source='none')
        save_tables(self.tmp,dict(notes=[dict(row,reason='out_of_view'),dict(row,reason='unknown')],
                                  differences=[]))
        with (self.tmp/'review.csv').open(encoding='utf-8-sig') as fp:
            rows=list(csv.reader(fp))
        self.assertIn('画外',rows[1][11])
        self.assertEqual(rows[2][11],'待复核')


class Journal(Scratch):
    def test_replaced_original_blocks_change_and_undo(self):
        doc=Score(self.tmp)
        doc.set_finger(0,'R1')
        saved=doc.path.read_bytes()
        original=self.xml.read_bytes()
        self.xml.write_bytes(original+b' ')
        with self.assertRaisesRegex(ValueError,'原谱'):doc.set_finger(0,'L1')
        with self.assertRaisesRegex(ValueError,'原谱'):doc.travel()
        self.assertEqual(doc.path.read_bytes(),saved)
        self.assertEqual(doc.label(0),'R1')
        self.assertEqual(len(doc.undo),1)
        self.xml.write_bytes(original)
        doc.travel()
        self.assertFalse(Score(self.tmp).label(0))
        doc.travel(True)
        self.assertEqual(Score(self.tmp).label(0),'R1')

    def test_stale_editor_and_failed_save(self):
        a,b=Score(self.tmp),Score(self.tmp)
        a.set_finger(0,'L4')
        with self.assertRaises(ValueError):b.set_finger(0,'R1')
        with patch('scoreedit.publish_file',side_effect=PermissionError('busy')):
            with self.assertRaises(PermissionError):a.set_finger(0,'L3')
        self.assertEqual(a.label(0),'L4')
        self.assertEqual(Score(self.tmp).label(0),'L4')
        self.assertFalse(list(a.path.parent.glob('.edit-*')))

    def test_changed_during_export_leaves_no_revision(self):
        first=Score(self.tmp)
        first.set_finger(0,'L2')
        def changed(*a,**kw):
            Score(self.tmp).set_finger(0,'R4')
            return {}
        with patch('engrave.render',changed):
            with self.assertRaisesRegex(ValueError,'导出期间'):first.export()
        self.assertEqual(Score(self.tmp).label(0),'R4')
        self.assertFalse((self.tmp/'revisions').exists())
        self.assertFalse(list(self.tmp.glob('export-*')))


class Export(Scratch):
    def test_failed_fallback_then_retry(self):
        initial=self.xml.read_bytes()
        def convert(_,src,dest,log):
            if dest.suffix=='.pdf':raise RuntimeError('pdf failed')
            dest.write_bytes(b'temporary')
        def batch(_,src,project,pdf,log,midi):
            project.write_bytes(b'partial')
            raise RuntimeError('batch failed')
        with patch('engrave.executable',return_value='unused'),patch('engrave._export_pair',batch), \
                patch('engrave.convert',convert):
            with self.assertRaisesRegex(RuntimeError,'pdf failed'):
                engrave.render(self.tmp,lambda _:None)
            self.assertEqual(list(self.tmp.iterdir()),[self.xml])
            with patch('engrave.convert',side_effect=lambda _,s,d,l:d.write_bytes(b'valid')), \
                    patch('engrave._validate',return_value={'pdf_pages':1}):
                result=engrave.render(self.tmp,lambda _:None)
            self.assertEqual(result['pdf_pages'],1)
        self.assertEqual(self.xml.read_bytes(),initial)
        self.assertEqual(self.xml.with_suffix('.mscz').read_bytes(),b'valid')

    def test_busy_output_rolls_back_only_new_files(self):
        rename=Path.rename
        def busy(src,dst):
            if dst.suffix=='.pdf':
                dst.write_bytes(b'external')
                raise FileExistsError('race')
            return rename(src,dst)
        def batch(_,src,project,pdf,log,midi):
            for f in (project,pdf):f.write_bytes(b'new')
        with patch('engrave.executable',return_value='unused'),patch('engrave._export_pair',batch), \
                patch('engrave._validate',return_value={}),patch.object(Path,'rename',busy):
            with self.assertRaises(FileExistsError):engrave.render(self.tmp,lambda _:None)
        self.assertFalse(self.xml.with_suffix('.mscz').exists())
        self.assertEqual(self.xml.with_suffix('.pdf').read_bytes(),b'external')

    def test_regular_score_needs_no_projection(self):
        self.assertIsNone(printing.prepare(ET.parse(self.xml).getroot(),self.tmp))

    def test_broken_midi_cannot_publish_the_other_formats(self):
        def batch(_,src,project,pdf,log,midi):
            for f in (project,pdf,midi):f.write_bytes(b'invalid')
        with patch('engrave.executable',return_value='unused'),patch('engrave._export_pair',batch), \
                patch('engrave.convert',side_effect=lambda _,s,d,l:d.write_bytes(b'invalid')):
            with self.assertRaisesRegex(ValueError,'MIDI'):
                engrave.render(self.tmp,lambda _:None,include_midi=True)
        self.assertEqual(list(self.tmp.iterdir()),[self.xml])

    def test_shared_voice_numbers_get_separate_tracks(self):
        back=ET.Element('backup')
        ET.SubElement(back,'duration').text='24'
        root=source([token(staff=1),back,token(staff=2)])
        path,expected,padded,changed=printing.prepare(root,self.tmp)
        copy=Notation(ET.parse(path).getroot())
        self.assertEqual(printing._events(copy),expected)
        self.assertEqual({n.voice for n in copy.by_bar[0]},{'1','5'})
        self.assertFalse(padded)
        self.assertEqual(changed,[0])
        self.assertNotIn('_shipu',path.read_text('utf8'))


class GraceEdits(Scratch):
    @staticmethod
    def data(overlap=False):
        note=token()
        root=source([note])
        mid=mido.MidiFile(type=1,ticks_per_beat=480)
        mid.add_track().append(mido.MetaMessage('set_tempo',tempo=615385))
        track=mid.add_track()
        hit=mido.Message('note_on',channel=3,note=64,velocity=71)
        track.append(hit)
        if overlap:track.append(hit.copy(time=10))
        track.append(mido.Message('control_change',channel=3,control=64,value=105,time=22))
        track.append(hit.copy(velocity=0,time=458))
        if overlap:track.append(hit.copy(velocity=0,time=40))
        for tr in mid.tracks:tr.append(mido.MetaMessage('end_of_track',time=120))
        return mid,PlaybackEdits(Notation(root),mid,dict(bars=[dict(q=0)],summary=dict(playback=dict(attacks=1+overlap))))

    def test_unmodified_track_and_one_velocity(self):
        orig,edits=self.data()
        dest=self.tmp/'check.mid'
        doc=Score(self.tmp)
        edits.write(doc,[],dest)
        self.assertEqual(mido.MidiFile(dest).tracks,orig.tracks)
        edits.write(doc,[dict(kind='dynamics',uids=[0])],dest)
        changed=mido.MidiFile(dest)
        self.assertEqual(changed.tracks[1][0].velocity,90)
        self.assertEqual(changed.tracks[1][0].channel,3)
        self.assertEqual(changed.tracks[1][1:],orig.tracks[1][1:])
        self.assertEqual(changed.tracks[0],orig.tracks[0])

    def test_ambiguous_overlap_is_never_deleted(self):
        _,edits=self.data(overlap=True)
        op=dict(kind='remove',uid=0,pitch=64)
        self.assertFalse(edits.eligible([op]))
        with self.assertRaises(ValueError):edits.write(Score(self.tmp),[op],self.tmp/'reject.mid')
        self.assertFalse((self.tmp/'reject.mid').exists())

    def test_grace_does_not_mask_an_unrelated_shift(self):
        plain=ET.Element('measure')
        grace=ET.Element('measure')
        ET.SubElement(ET.SubElement(grace,'note'),'grace')
        root=ET.Element('part')
        root.extend([plain,grace])
        s=Obj(tree=root,bars=[Obj(start=0,node=plain),Obj(start=1,node=grace)],
              attacks=[Obj(quarter=.25,pitch=64)],end=2.)
        msg=mido.Message('note_on',note=64,velocity=64)
        self.assertTrue(_ornament_layout(s,[[(120,0,msg)]],480))
        self.assertFalse(_ornament_layout(s,[[(160,0,msg)]],480))
        self.assertFalse(_ornament_layout(s,[[(600,0,msg)]],480))


if __name__=='__main__':
    unittest.main()
