"""Small, deterministic tests. No model downloads, API secrets or application settings."""
from pathlib import Path
from types import SimpleNamespace as Obj
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import sys
import unittest
import xml.etree.ElementTree as ET

import mido
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
sys.path.insert(0,str(ROOT/'tests/vision'))
from music.tempo import fit,Clock,original_tempo
from music.harmony import _respell,_tonic
from music.expression import phrasing,annotate,expressive_midi
from music.timeline import Bar,Timeline
from music.review import releases
from music.cloud import parse_checks,review_symbols
from fusion.audio import observations
from fusion.consensus import reconcile
from fusion.sequence import feasible,refine
from vision.cloud import VisionCloud,_contact,_tilt
from vision.motion import KeyMotion
from vision.pianolite import WindowCheck
from responses import Settings,APIError
from test_responses import Mock


def performance(bpms):
    mid=mido.MidiFile(type=0,ticks_per_beat=480)
    tr=mid.add_track()
    for i,bpm in enumerate(bpms):
        tr.append(mido.MetaMessage('set_tempo',tempo=int(mido.bpm2tempo(bpm)),time=1920 if i else 0))
    return mid


class Tempo(unittest.TestCase):
    def test_changing_tempo_and_printed_text(self):
        rates=np.array([96]*4+[110]*4+[105,99,92,85]+[110]*4)
        x=np.arange(65.)
        t=np.r_[0,np.cumsum(np.repeat(60/rates,4))]
        c=fit(x,t,x)
        self.assertLess(np.median(abs(c.time(x)-t)),.03)
        self.assertTrue((np.diff(c.seconds)>0).all())
        np.testing.assert_allclose(c.quarter(c.time(x)),x,atol=1e-7)
        s=Obj(bars=[Bar(str(i+1),ET.Element('measure'),4*i,24,(4,4),0,4) for i in range(16)])
        _,labels=phrasing(s,c)
        self.assertEqual(labels,{0:'bpm',4:'bpm',8:'rit.',12:'a tempo'})
        rate=original_tempo(performance(rates),x,t+.004,x)
        self.assertEqual(rate.method,'midi')
        self.assertAlmostEqual(rate.time(0),0,places=6)
        np.testing.assert_allclose(rate.bpm,np.repeat(rates,4),atol=.001)

    def test_steady_rubato_pause_and_outlier(self):
        x=np.arange(40)*.5
        q=np.arange(21.)
        y=1.5+x*.6+.006*np.sin(x)
        clock=fit(x,y,q)
        self.assertEqual(clock.method,'steady')
        y[16:]+=1.1
        y[28]+=.09
        clock=fit(x,y,q)
        self.assertTrue(clock.pauses)
        self.assertLess(abs(clock.time(10)-y[20]),.05)
        self.assertTrue(np.isfinite(clock.bpm).all())
        self.assertTrue((clock.bpm>0).all())
        self.assertTrue(np.isfinite(fit([.5],[.3],[0,1]).bpm[0]))

    def test_pickup_tie_and_cross_staff(self):
        xml="""<score-partwise><part><measure number="0" implicit="yes">
        <attributes><divisions>24</divisions><key><fifths>0</fifths></key>
        <time><beats>3</beats><beat-type>4</beat-type></time></attributes>
        <note><pitch><step>C</step><octave>4</octave></pitch><duration>24</duration>
        <tie type="start"/><staff>2</staff></note></measure>
        <measure number="1"><note><pitch><step>C</step><octave>4</octave></pitch>
        <duration>24</duration><tie type="stop"/><staff>2</staff></note>
        <note><pitch><step>E</step><octave>4</octave></pitch><duration>48</duration><staff>1</staff></note>
        <backup><duration>72</duration></backup><note><rest/><duration>72</duration><staff>2</staff></note>
        </measure></part></score-partwise>"""
        notes=[dict(input_id=i,midi=p,onset_s=t,offset_s=t+.3,velocity=64+10*i)
               for i,(t,p) in enumerate([(0.,60),(1.,64)])]
        pieces=[[0,60,True,0.],[0,60,False,0.],[1,64,True,1.]]
        with TemporaryDirectory() as tmp:
            base=Path(tmp)
            src=base/'input.xml'
            src.write_text(xml,encoding='utf8')
            s=Timeline(src,pieces,notes)
            self.assertEqual([b.length for b in s.bars],[1,3])
            self.assertEqual(s.by_id[0].length,2)
            c=Clock(np.arange(5.),np.arange(5.)*.5,'midi',[])
            annotate(s,c)
            s.save(base/'score.musicxml')
            self.assertEqual(Timeline(base/'score.musicxml',pieces,notes).end,4)
            midi=mido.MidiFile(type=1,ticks_per_beat=480)
            for _ in range(3):midi.add_track()
            midi.tracks[1].append(mido.Message('note_on',note=60))
            midi.tracks[1].append(mido.Message('note_off',note=60,time=960))
            midi.save(base/'duet.mid')
            out=base/'new.mid'
            playback=expressive_midi(base/'duet.mid',out,midi,s,c,[dict(q=0.,name='C')])
            self.assertEqual(playback['source'],'engraved')
            self.assertEqual(playback['velocity_mapped'],2)
            reopened=mido.MidiFile(out)
            self.assertEqual([m.velocity for m in reopened if m.type=='note_on'],[64,74])
            self.assertTrue(any(m.type=='note_on' and m.note==60 for m in reopened.tracks[2]))

    def test_pedal_does_not_overwrite_key_release(self):
        s=Obj(audio=[dict(input_id=i,midi=64,onset_s=t,offset_s=t+.2,velocity=56)
                     for i,t in enumerate((0,.6))],by_id={})
        mid=mido.MidiFile(type=0,ticks_per_beat=480)
        tr=mid.add_track()
        tr.extend([mido.Message('control_change',control=64,value=127),
                   mido.Message('control_change',control=64,value=0,time=960)])
        rows=releases(s,None,mid)
        self.assertEqual([r['key_up_s'] for r in rows],[.2,.8])
        self.assertEqual([r['pedal_end_s'] for r in rows],[.6,1.])


class Evidence(unittest.TestCase):
    def test_octave_alert_preserves_real_octaves(self):
        class Opinions:
            def __init__(self,weak):self.weak=weak
            def evidence(self,p,t):
                return dict(frame=.16,onset=.32) if self.weak and p==83 else dict(frame=.8,onset=.7)
        notes=[Obj(pitch=p,start=0,end=.25,velocity=80) for p in (71,83)]
        self.assertEqual(observations(notes,notes,Opinions(True))[1]['issue'],'octave')
        self.assertIsNone(observations(notes,notes,Opinions(False))[1]['issue'])
        self.assertEqual(len(notes),2)

    def test_repeated_octave_requires_review_even_if_soundfont_prefers_a_cut(self):
        from music.review import _audio
        from music.feedback import note_proposals
        from copy import deepcopy
        def row(p,t):
            return dict(midi=p,onset_s=t,primary=True,second=True,supported=True,
                        velocity=70,issue=None,offset_s=t+.2)
        rows=[row(p,t) for t in (1.,2.) for p in (48,60)]
        rows.append(dict(row(60,3.),issue='octave',supported=False,lower_velocity=80))
        n=Obj(pitch=60,uid=0,index=7,bar=Obj(number='1'))
        score=Obj(audio=[dict(rows[-1],input_id=0)],by_id={0:n},bars=[Obj(start=0)])
        state=Obj(spectral_gap=lambda *a:.2)
        def test(data,protected):
            issue,=list(_audio(score,{'notes':data},None))
            self.assertEqual(issue['edit']['kind'],'audio_only')  # manual action remains
            self.assertEqual(issue['edit'].get('manual_only',False),protected)
            attempts=note_proposals({'issues':[dict(issue,id=0)]},[],state)
            self.assertEqual(len(attempts),0 if protected else 1)
        test(rows,True)
        test(rows[2:],False)  # one earlier chord is not enough
        for delta in ({'velocity':25},{'second':False},{'midi':48,'onset_s':1.8}):
            data=deepcopy(rows)
            data[2 if 'midi' in delta else -1].update(delta)
            test(data,False)
        data=deepcopy(rows)
        data[-1].update(second=False,independent={'onset':.32,'delta_ms':12})
        test(data,True)
        data[-1]['independent']['delta_ms']=81
        test(data,False)
        data=deepcopy(rows)
        data[3].update(supported=False)
        test(data,False)
        data=deepcopy(rows)
        data[2]['onset_s']=data[3]['onset_s']=1.05
        test(data,False)

    def test_chord_and_occlusion(self):
        self.assertTrue(feasible(60,1,67,5,'R'))
        self.assertFalse(feasible(60,5,67,1,'R'))
        self.assertFalse(feasible(60,2,62,2,'L'))
        self.assertFalse(feasible(60,1,80,4,'R'))
        r=dict(input_id=0,hand='R',midi=60,video_s=.04,onset_s=.04,source='matched',
               finger=None,reason='weak_finger',evidence=dict(frame=1,right=.96,left=.01))
        f=np.zeros((4,88,11));good=np.zeros((4,88),bool);motion=np.ones((4,88,4))
        self.assertEqual(refine([r],f,good,motion)['promoted'],0)
        self.assertIsNone(r['finger'])
        tracker=KeyMotion()
        for state in (True,False,True):tracker.observe(np.zeros((144,800),np.uint8),state)
        self.assertFalse(tracker.finish().any())

    def test_timing_window_index(self):
        def forward(model,batch,device):
            val=np.asarray(batch,dtype=np.float32)[:,:,0,0,None,None]
            return np.broadcast_to(val,(*val.shape[:2],4,88)),np.broadcast_to(val,(*val.shape[:2],88,11))
        for length in (25,40,92):
            with patch('vision.pianolite._forward',forward):
                check=WindowCheck(None,'cpu')
                for i in range(length):check.add(np.full((2,2),i,np.uint8))
                p,f=check.finish(length)
                np.testing.assert_array_equal(p[:,0,0],np.arange(length))
                np.testing.assert_array_equal(f[:,0,0],np.arange(length))

    def test_visual_confirmation_disables_delete(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/'analysis/musical.json'
            path.parent.mkdir()
            item=dict(id=0,category='音符',priority=2,detail='octave',edit=dict(kind='audio_only',input_id=0))
            path.write_text(json.dumps(dict(issues=[item])),encoding='utf8')
            report=dict(notes=[dict(input_id=0,visual_id=1)],differences=[])
            reconcile(root,report)
            self.assertIsNone(json.loads(path.read_text(encoding='utf8'))['issues'][0]['edit'])
            report['notes'][0]['visual_id']=None
            reconcile(root,report)
            self.assertEqual(json.loads(path.read_text(encoding='utf8'))['issues'][0]['edit']['kind'],'audio_only')

    def test_enharmonic_keeps_pitch(self):
        n=ET.fromstring('<note><pitch><step>G</step><alter>-1</alter><octave>4</octave></pitch></note>')
        _respell(Obj(pitches=[(n,66,0)]),2)
        self.assertEqual(n.findtext('pitch/step'),'F')
        self.assertEqual(n.findtext('pitch/alter'),'1')


class Privacy(unittest.TestCase):
    def test_no_raw_provider_content(self):
        self.assertEqual(_contact(dict(visibility='occluded',finger=1,hand='R')),dict(visibility='occluded'))
        self.assertNotIn('finger',_contact(dict(visibility='clear',hand='R',finger=True)))
        self.assertEqual(_tilt(dict(roll=99)),0)
        with self.assertRaises(APIError):parse_checks(dict(checks=[dict(id=1,result='inspect')]),{2})
        with self.assertRaises(APIError):parse_checks(dict(checks=[dict(id=True,result='inspect')]),{1})

    def test_numeric_request_and_cache(self):
        with TemporaryDirectory() as temp,Mock() as server:
            root=Path(temp)
            work=root/'analysis'
            work.mkdir()
            bar=dict(bar='5',q=16,start_s=9.,bpm=110,fifths=2,meter='4/4')
            plan=dict(title='private title',issues=[dict(id=7,category='调性',bar='5',detail='private text')],bars=[bar])
            notes=[dict(bar='5',midi=62,staff=1,voice='1',q=16,written_end_s=9.52,onset_s=9.05)]
            (work/'musical.json').write_text(json.dumps(plan),encoding='utf8')
            (work/'articulation.json').write_text(json.dumps(notes),encoding='utf8')
            cfg=Settings(endpoint=server.url,model='selected-by-user',auth='none',request_limit=1)
            server.answer=dict(checks=[dict(id=7,result='inspect',bad='do not store')],bad='do not store')
            cloud=VisionCloud({},lambda _:None,cfg,cache=root/'cache')
            review_symbols(root,cloud)
            review_symbols(root,cloud)
            self.assertEqual(cloud.summary['requests'],1)
            self.assertEqual(cloud.summary['hits'],1)
            self.assertEqual(server.bodies[0]['model'],'selected-by-user')
            self.assertFalse(server.bodies[0]['store'])
            self.assertNotIn('private',json.dumps(server.bodies))
            self.assertEqual(len(server.bodies[0]['input'][0]['content']),1)
            self.assertNotIn('do not store',next((root/'cache').glob('*')).read_text(encoding='utf8'))
            self.assertEqual(json.loads((work/'musical.json').read_text(encoding='utf8'))['issues'][0]['cloud'],'建议复查')


class AcousticSafety(unittest.TestCase):
    def test_delay_silence_and_mismatch(self):
        from music.acoustics import Alignment,Comparison,Features,FPS
        rng=np.random.default_rng(391)
        x=rng.random(1500,dtype=np.float32)
        def features(a):
            y=np.zeros((len(a),88),np.float32)
            y[:,45]=1.
            return Features(y,a,np.ones_like(a),y)
        ref=features(np.pad(x,(24,0)))
        synth=features(x)
        sync=Alignment.estimate(ref,synth,.21,len(x)/FPS)
        self.assertAlmostEqual(sync.lag_s,.24)
        self.assertTrue(np.array_equal(sync.original,sync.rendered+24))
        state=Comparison.measure(ref,synth,sync)
        self.assertEqual(state.stats()['error'],0.)
        with self.assertRaises(ValueError):
            Alignment.estimate(ref,features(np.zeros_like(x)),0,15)
        with self.assertRaises(ValueError):
            Alignment.estimate(ref,features(rng.random(len(x),dtype=np.float32)),0,15)
        with self.assertRaises(ValueError):
            Comparison.measure(ref,features(x[:800]),sync)

    def test_local_failure_global_failure_and_untouched_passage(self):
        from music.feedback import decision
        change=dict(kind='dynamics',bar='6',time=1.,end=2.)
        def state(err,local,unrelated):
            return Obj(error=np.array([err]*300+[unrelated]*300),
                       local=lambda a,b:local,stats=lambda:dict(error=err,pitch=.1,onset=.1,volume=.1))
        original=state(.1,.2,.1)
        self.assertTrue(decision(original,state(.09,.1,.1),[change])[0])
        for bad in (state(.09,.23,.1),state(.11,.1,.1),state(.09,.1,.111)):
            ok,_,_,why=decision(original,bad,[change])
            self.assertFalse(ok)
            self.assertTrue(why)


if __name__=='__main__':
    unittest.main(verbosity=2)
