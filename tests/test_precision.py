"""Deterministic checks using timing arrays, isolated events and mock exports."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
from unittest.mock import patch
import sys
import unittest
import xml.etree.ElementTree as ET

import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))

from engine import fingerprint
from music.acoustics import Alignment,Comparison,Features
from music.audit import _pair
from music.feedback import decision
from music.pulse import proposals,witnesses
from music.tempo import Clock


def features(x,level=None):
    bins=np.zeros((len(x),88),np.float32)
    if level is None:level=np.ones(len(x),np.float32)
    bins[level>0,36]=1.
    return Features(bins,x,level,bins)


class ComparisonTests(unittest.TestCase):
    def test_silence_is_zero_and_spurious_tail_costs_something(self):
        x=np.zeros(300,np.float32)
        levels=x.copy()
        levels[:100]=1
        other=levels.copy()
        other[180:260]=.7
        sync=Alignment(np.arange(300),np.arange(300),0.,1.)
        clean=features(x,levels)
        same=Comparison.measure(clean,clean,sync)
        bad=Comparison.measure(clean,features(x,other),sync)
        self.assertEqual(same.stats()['error'],0)
        self.assertEqual(same.stats()['quiet'],0)
        self.assertGreater(bad.stats()['error'],0)
        self.assertGreater(bad.stats()['quiet'],0)
        self.assertTrue(decision(bad,same,[dict(kind='dynamics',time=1.8,end=2.6,bar='1')])[0])

    def test_late_start_and_delay(self):
        rng=np.random.default_rng(851)
        x=np.r_[np.zeros(5600),rng.random(8400)].astype(np.float32)
        sync=Alignment.estimate(features(np.pad(x,(17,0))),features(x),0.,140.)
        self.assertEqual(sync.lag_s,.17)
        self.assertTrue(np.all(sync.original-sync.rendered==17))
        with self.assertRaises(ValueError):
            Alignment.estimate(features(x),features(np.zeros_like(x)),0,140.)

    def test_regression_straddling_boundary_vetoes_global_improvement(self):
        old=np.full(900,.10)
        trial=old.copy()
        trial[275:325]+=.026
        trial[:200]-=.045
        def state(x):
            return Obj(error=x,stats=lambda:dict(error=x.mean(),pitch=.1,onset=.1,volume=.1),
                       local=lambda a,b:x[round(a*100):round(b*100)].mean())
        actions=[dict(kind='dynamics',time=0,end=1.8,bar='1')]
        ok,_,local,reason=decision(state(old),state(trial),actions)
        self.assertLess(trial.mean(),old.mean())
        self.assertTrue(local[0]['improved'])
        self.assertFalse(ok)
        self.assertIn('退步',reason)

    def test_repeated_key_and_distant_singleton(self):
        self.assertEqual(_pair([(0,60),(.12,60)],[(.1,60),(.24,60)],.16),([],[]))
        self.assertEqual(_pair([(0,60),(.12,60)],[(.11,60)],.16),([(0,60)],[]))


class TimingEvidence(unittest.TestCase):
    def setUp(self):
        self.clock=Clock(np.array([0.,18.]),np.array([0.,9.]),'measured',[])
        # Abstract, constant-pitch timing groups with one misplaced record.
        self.notes={}
        for i in range(18):
            bar=Obj(meter=(4,4),fifths=0,number=str(i//4+1))
            self.notes[i]=Obj(quarter=float(i),bar=bar,pitch=61,staff=1,
                              element=ET.Element('note'),event=dict(onset_s=i*.5))
        self.score=Obj(by_id=self.notes)
        self.notes[8].quarter=12.

    def test_ambiguous_isolated_movement_needs_corroboration(self):
        for i,n in self.notes.items():n.pitch=i
        self.assertFalse(proposals(self.score,self.clock)[0])
        moves=proposals(self.score,self.clock,({}, {8}))[0]
        self.assertEqual(set(moves),{8})
        self.assertEqual(moves[8].target,8.)
        self.assertEqual(moves[8].distance,1)
        self.notes[9].bar.meter=(3,4)
        self.assertFalse(proposals(self.score,self.clock,({}, {8}))[0])

    def test_repeat_vote_and_independent_veto(self):
        self.assertEqual(set(proposals(self.score,self.clock)[0]),{8})
        sheet={7:7.,8:8.5,9:9.}
        moves,info=proposals(self.score,self.clock,(sheet,set()))
        self.assertFalse(moves)
        self.assertEqual(info['vetoes'],1)
        self.clock.method='midi'
        self.assertFalse(proposals(self.score,self.clock)[0])

    def test_near_simultaneous_chord_with_repeated_key_is_not_rolled(self):
        from music.strikes import proposals as rolls
        def stroke(uid,q,t,key):
            return Obj(uid=uid,quarter=q,event=dict(onset_s=t,offset_s=t+.45),
                       element=ET.fromstring('<note><notations><arpeggiate/></notations></note>'),
                       staff=1,voice='1',length=1.,pitch=key,bar=Obj(divisions=48))
        group=[stroke(i,2.,.996+i*.001,60+i) for i in range(4)]
        # One earlier record of the first key ends exactly on this beat.
        changes=rolls(Obj(attacks=[stroke(4,1.,.5,60),*group]),self.clock)
        self.assertEqual(set(changes),{0,1,2,3})
        self.assertEqual(changes[0],0)
        self.assertLess(max(map(abs,changes.values())),.5)
        for n in group:n.element.clear()
        self.assertFalse(rolls(Obj(attacks=group),self.clock))

    def test_distant_meter_change_survives_one_locally_verified_bar(self):
        from music.grid_review import _rephase
        lengths=np.r_[np.full(12,4.),np.full(6,3.),np.full(5,4.)]
        starts=np.r_[0.,np.cumsum(lengths[:-1])]
        axis=np.arange(0.,lengths.sum()+4,.5)
        def grid(i):
            x=axis.copy()
            x[i:]-=4
            return Obj(bar_lengths=lengths.copy(),bar_starts=starts.copy(),keys=np.zeros(len(lengths)),
                       meters=['4/4']*12+['3/4']*6+['4/4']*5,notes=np.column_stack((np.zeros(len(x)),x)))
        good=grid(48)
        self.assertEqual(_rephase(good,axis*.46)['separated_bars'],1)
        np.testing.assert_allclose(good.notes[:,1],axis)
        self.assertEqual(good.meters,['4/4']*13+['3/4']*6+['4/4']*5)
        np.testing.assert_allclose(np.diff(good.bar_starts),good.bar_lengths[:-1])
        for i in (48,96):
            boundary=grid(i)
            if i==48:boundary.keys[6:]=1
            before=boundary.notes.copy()
            self.assertIsNone(_rephase(boundary,axis*.46))
            np.testing.assert_array_equal(before,boundary.notes)

    def test_genuine_pause_does_not_move_later_events(self):
        from music.grid_review import _rephase
        axis=np.arange(100)*.5
        seconds=axis*.46
        seconds[48:]+=1.84
        doc=Obj(bar_lengths=np.full(13,4.),bar_starts=np.arange(13)*4.,keys=np.zeros(13),
                meters=['4/4']*13,notes=np.column_stack((np.zeros(len(axis)),axis)))
        self.assertIsNone(_rephase(doc,seconds))
        np.testing.assert_array_equal(doc.notes[:,1],axis)

    def test_stale_or_duplicate_optical_match_is_never_trusted(self):
        with TemporaryDirectory() as td:
            root=Path(td)
            (root/'scorevideo').mkdir()
            xml=root/'scorevideo/score.musicxml'
            mid=root/'performance.mid'
            xml.write_bytes(b'optical')
            mid.write_bytes(b'input')
            frames=[dict(midi=61,onset_s=.5,input_id=0)]
            link=dict(attack=True,audio_s=.5,q=1.,midi=61)
            stats=dict(status='aligned',total=1,matched=1,bars=1,sha256=fingerprint(mid))
            bar=dict(length=4,issues=[],audio=dict(total=1,matched=1,start_s=0,end_s=2))
            info=dict(status='ready',primary=False,clock_source='audio',compared=dict(audio=stats),
                      xml_sha256=fingerprint(xml))
            doc=dict(summary=info,bars=[bar],notes=[link])
            bars=dict(confirmed=[0,False,2],performance_sha256=fingerprint(mid))
            self.assertEqual(witnesses(root,frames,doc,bars),({0:1.},{0}))
            doc['notes'].append(link)
            self.assertEqual(witnesses(root,frames,doc,bars),({},{0}))
            doc['notes'].pop()
            mid.write_bytes(b'different')
            self.assertEqual(witnesses(root,frames,doc,bars),({},set()))


class ProtectedEditions(unittest.TestCase):
    def setUp(self):
        td=TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base=Path(td.name)
        self.xml=self.base/'score.musicxml'
        self.xml.write_bytes(b'original')
        self.report=dict(xml_sha256=fingerprint(self.xml),notes=[])

    def make(self,draft,callback):
        from fingering import writer
        def xml(src,dest,*args,**kwargs):dest.write_bytes(b'copy')
        with patch.object(writer,'write_xml',xml),patch.object(writer,'render',callback):
            return writer.edition(self.base,self.report,{'0':'R2'},draft=draft)

    @staticmethod
    def renderer(dest,emit,*,stem,**kwargs):
        for ext in ('.mscz','.pdf'):(dest/(stem+ext)).write_bytes(b'sample')
        return dict(pdf_pages=1)

    def test_failed_renderer_or_stale_source_leaves_no_partial_edition(self):
        def fail(*a,**kw):raise RuntimeError
        def race(*a,**kw):
            info=self.renderer(*a,**kw)
            self.xml.write_bytes(b'changed')
            return info
        for mode in (False,True):
            for emit,exc in ((fail,RuntimeError),(race,ValueError)):
                self.xml.write_bytes(b'original')
                with self.assertRaises(exc):self.make(mode,emit)
                self.assertEqual(list(self.base.iterdir()),[self.xml])

    def test_complete_editions_and_no_overwrite(self):
        folder,info=self.make(False,self.renderer)
        self.assertEqual(folder.parent,self.base/'confirmed')
        self.assertEqual(info['pdf_pages'],1)
        self.assertEqual({p.suffix for p in folder.iterdir()},{'.json','.musicxml','.mscz','.pdf'})
        self.make(True,self.renderer)
        with self.assertRaises(FileExistsError):self.make(True,self.renderer)
        self.assertEqual(len(list(self.base.glob('fingering_draft.*'))),3)
        self.assertEqual(self.xml.read_bytes(),b'original')

    def test_stale_input_and_old_feedback_compatibility(self):
        from music.feedback import _check_inputs
        from scoreedit import matching_feedback
        (self.base/'feedback').mkdir()
        better=self.base/'feedback/score.musicxml'
        better.write_bytes(b'trial')
        legacy=dict(schema=1,status='improved',sha256=fingerprint(better),base_xml=fingerprint(self.xml))
        self.assertTrue(matching_feedback(self.base,legacy))
        midi=self.base/'score.mid'
        performance=self.base/'performance.mid'
        midi.write_bytes(b'preview')
        performance.write_bytes(b'input')
        plan=dict(xml_sha256=fingerprint(self.xml),midi_sha256=fingerprint(performance),
                  playback_sha256=fingerprint(midi))
        _check_inputs(self.base,plan)
        midi.write_bytes(b'other')
        with self.assertRaisesRegex(ValueError,'改变'):_check_inputs(self.base,plan)
        self.assertTrue(matching_feedback(self.base,legacy))
        better.write_bytes(b'stale')
        self.assertFalse(matching_feedback(self.base,legacy))

    def test_earlier_attack_remains_in_its_measure_preview(self):
        from ui.musicreview import _gesture_bars
        from pianoplayer import NoteSequence
        line=NoteSequence([(.90,1.3,60,70),(1.02,1.3,64,67)],2.)
        line.bars=[0.,1.]
        line.numbers=['1','2']
        line.starts={0:1.,1:1.}
        line.rapid=line.ornaments=line.glissandi=line.graces={}
        line.rolls={0:(.90,1.3,60,70),1:(1.02,1.3,64,67)}
        line.bar_at=lambda t:int(t>=1)
        table=_gesture_bars(line,[dict(bar='1'),dict(bar='2')])
        self.assertEqual(table[0],[])
        self.assertEqual(len(table[1]),2)
        np.testing.assert_allclose(sorted(row[0] for row in table[1]),[0,.12])

    def test_cancel_does_not_change_foreign_or_invalid_records(self):
        from ui.jobs import Jobs,Task
        for index,(content,inside) in enumerate((('[1]',True),('{"status":"running"}',False),
                                                 ('{"status":"running"}',True))):
            base=self.base/'queue'
            folder=(base if inside else self.base/'other')/str(index)/'task'
            folder.mkdir(parents=True)
            record=folder/'run.json'
            record.write_text(content,'utf8')
            jobs=Jobs(base)
            task=Task({},'sample',dest=folder,state='处理中')
            jobs.tasks=[task]
            jobs.active=0
            jobs.aborted=True
            jobs.proc=Obj(readAllStandardOutput=lambda:b'@shipu null\n@shipu [1,2]\n@shipu {"x":2}\n',
                          deleteLater=lambda:None)
            with patch('ui.jobs.QTimer'):jobs.finish(-1)
            self.assertEqual(jobs.active,-1)
            self.assertEqual(task.state,'已取消')
            if index!=2:self.assertEqual(record.read_text('utf8'),content)
            else:self.assertIn('cancelled',record.read_text('utf8'))

    def test_invalid_filename_does_not_become_a_device_name(self):
        from pipeline import task_root
        self.assertEqual(task_root(Path('CON.mkv'),self.base),self.base/'_CON')
        self.assertEqual(task_root(Path('lpt2.take.mid'),self.base),self.base/'_lpt2.take')


if __name__=='__main__':unittest.main()
