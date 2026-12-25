"""Local MediaPipe gates, timing fallbacks and cross-modal score checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import json
import sys
import unittest

import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from engine import bundle
from fusion.contact import review
from fusion.consensus import reconcile, attach_evidence
from reuse import _success
from vision.hands import Track, View, capacity
from vision.keyboard import key_x
from vision.assist import _tracking
from vision.video import frames
from music.grid_review import _skip_bar,_accept


def row(i=0,pitch=60,code=8,t=.5,**updates):
    note=dict(input_id=i,hand=None,finger=None,evidence={'finger':code},source='guided',
              visual_id=None,reason='weak_finger',residual_ms=None,midi=pitch,
              onset_s=t,offset_s=t+.2,video_s=t)
    return dict(note,**updates)


class StrictReview(unittest.TestCase):
    def setUp(self):
        self.stats=dict(shift_s=0.,rate=1.)
        self.good=np.ones((25,88),bool)
        self.hand=Track(np.full((30,10,2),np.nan),np.ones((30,2)),dict(fps=30))
        self.hand.xy[:,7]=[key_x(60,52),.5]
    def resolve(self,rows,second=None):
        return review(rows,second or rows,self.stats,self.hand,self.good)

    def test_multi_frame_and_two_windows(self):
        a=row()
        self.assertEqual(self.resolve([a])['promoted'],1)
        self.assertEqual((a['hand'],a['finger'],a['contact']['action']),('R',3,'added'))
        self.assertGreaterEqual(a['contact']['votes'],2)
        self.assertTrue(a['contact']['matches_both'])
        a=row()
        self.assertEqual(self.resolve([a],[row(code=9)])['promoted'],0)
        self.hand.confidence[:]=0
        self.hand.confidence[14]=1
        self.assertEqual(self.resolve([row()])['promoted'],0)
        self.hand.confidence[:]=1
        self.good[13,60-21]=False
        self.assertEqual(self.resolve([row()])['promoted'],0)

    def test_ambiguous_offscreen_and_wrong_hand(self):
        for a in (row(reason='not_aligned'),row(hand='L'),row(reason='ambiguous'),
                  row(reason='out_of_view'),row(residual_ms=55.1),row(pitch=17)):
            self.assertEqual(self.resolve([a])['promoted'],0)
        self.hand.xy[:,6]=self.hand.xy[:,7]
        self.assertEqual(self.resolve([row()])['promoted'],0)

    def test_strong_conflict_abstains(self):
        a=row(hand='R',code=7,finger=2,reason='candidate')
        self.assertEqual(self.resolve([a])['deferred'],1)
        self.assertIsNone(a['finger'])
        self.assertEqual(a['reason'],'contact_conflict')
        self.assertEqual(a['contact']['original_finger'],2)
        self.assertEqual(a['contact']['finger'],3)
        a=row(hand='R',finger=3,reason='candidate')
        self.assertEqual(self.resolve([a])['confirmed'],1)
        self.assertEqual(a['finger'],3)

    def test_concurrent_duplicate_finger_blocked(self):
        rows=[row(),row(1,64,8,hand='R',finger=3,reason='candidate')]
        self.assertEqual(self.resolve(rows)['blocked'],1)
        self.assertIsNone(rows[0]['finger'])
        self.assertEqual(rows[1]['finger'],3)

    def test_bad_tracking_never_leaves_half_an_update(self):
        rows=[row(),row(1)]
        with self.assertRaises(IndexError):
            self.resolve(rows,[row()])
        self.assertFalse(any('contact' in r or r['finger'] for r in rows))

    def test_correction_veto_and_reconsideration(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            a=row()
            self.resolve([a])
            e=dict(kind='audio_only',midi=60,onset_s=.5,video_s=.5,input_id=0)
            items,counts=attach_evidence(p,[a],[e],[],self.stats)
            self.assertFalse(items)
            self.assertEqual(counts['vetoed'],dict(contact_confirmed=1))
            issue=dict(id=11,category='音符',edit=e,detail='x',priority=2)
            file=p/'analysis/musical.json'
            file.parent.mkdir()
            file.write_text(json.dumps(dict(issues=[issue],summary={})),encoding='utf8')
            b=dict(a,input_id=1,visual_id=4,onset_s=.75,score=dict(staff=2,bar='4',xml_index=6))
            a.update(score=dict(staff=2,bar='4',xml_index=5))
            report=dict(notes=[a,b],differences=[])
            reconcile(p,report)
            self.assertIsNone(json.loads(file.read_text('utf8'))['issues'][0]['edit'])
            a['visual_id']=3
            for _ in range(2):
                counts=reconcile(p,report)
                self.assertEqual(counts,dict(issues=2,categories={'音符':1,'双手':1}))
            data=json.loads(file.read_text('utf8'))['issues']
            self.assertTrue(all(r.get('edit') is None for r in data))
            self.assertEqual({i['id'] for i in data},{11,12})
            b['onset_s']=a['onset_s']
            self.assertEqual(reconcile(p,report)['issues'],1)
            reconcile(p,dict(notes=[],differences=[]))
            self.assertEqual(json.loads(file.read_text('utf8'))['issues'][0]['edit'],e)
            a['visual_id']=None
            a['contact']['action']='conflict'
            self.assertEqual(len(attach_evidence(p,[a],[e],[],self.stats)[0]),1)


class HandRuntime(unittest.TestCase):
    def test_flip_and_homography(self):
        pts=np.array([[30,90],[550,90],[550,170],[30,170]])
        for xx,yy,flip in ((False,False,None),(True,False,1),(False,True,0),(True,True,-1)):
            raw=pts.copy()
            if xx:raw[:,0]=579-raw[:,0]
            if yy:raw[:,1]=319-raw[:,1]
            v=View(dict(width=580,height=320,corners=raw.tolist()))
            self.assertEqual(v.flip,flip)
            point=(290/580,(130-v.origin)/(v.band[1]-v.band[0]))
            xy,conf=v.project({1:(.9,[point]*5)})
            np.testing.assert_allclose(xy[5],[26,.5],atol=.0001)
            np.testing.assert_allclose(conf,[0,.9])
        with self.assertRaises(ValueError):
            View(dict(width=580,height=320,corners=[[0,0]]*4))

    def test_capacity_fast_and_unavailable(self):
        with patch('vision.hands.os.cpu_count',return_value=24):
            self.assertEqual(capacity(9,'cuda',(1920,1080)),1)
            self.assertEqual(capacity(80,'cuda',(1920,1080)),3)
            self.assertEqual(capacity(300,'cpu',(7680,4320)),1)
        with patch('vision.hands.track',side_effect=OSError('not loaded')) as fn:
            for enabled,cal,status in [(False,{},'fast'),(True,dict(method='rectified'),'cropped')]:
                meta={}
                with _tracking(None,cal,1,'cpu',enabled,meta,lambda t:None) as work:
                    self.assertIsNone(work)
                self.assertEqual(meta['mediapipe']['status'],status)
            fn.assert_not_called()
        self.assertFalse(_success(dict(status='complete',vision=dict(status='ready',mediapipe={'status':'fallback'}))))

    def test_rgb_band_partition_matches_full_decode(self):
        sample=sorted((ROOT/'tests/vision/samples').glob('*.mp4'))[0]
        with frames(sample,(320,180),rgb_band=(0,180),fps=30,limit=20) as video:
            baseline=[img[23:107] for img in video]
        with frames(sample,(320,180),rgb_band=(23,107),fps=30,first_frame=8,limit=12) as video:
            sliced=list(video)
        np.testing.assert_array_equal(sliced,baseline[8:])

    def test_native_model_in_memory(self):
        from vision.hand_runtime import Runtime
        self.assertTrue((bundle('mediapipe')/'hand_landmarker.task').is_file())
        rgb=np.zeros((192,320,3),dtype='uint8')
        rt=Runtime()
        with rt.tracker() as recognize:
            self.assertEqual(recognize(rgb,0),{})
            with self.assertRaises(ValueError):recognize(rgb[:,::-1],33)
            self.assertEqual(recognize(rgb,66),{})


class Ties(unittest.TestCase):
    def project(self,p,*,gap=False,ambiguous=False,voice='5'):
        from scoreedit import Score
        first=('<note><pitch><step>C</step><octave>4</octave></pitch><duration>24</duration>'
               '<tie type="start"/><voice>6</voice><staff>2</staff></note>')
        more=('<note><pitch><step>C</step><octave>4</octave></pitch><duration>48</duration>'
              f'<tie type="stop"/><voice>{voice}</voice><staff>2</staff></note>')
        if gap:more='<forward><duration>6</duration></forward>'+more
        if ambiguous:
            more+='<backup><duration>48</duration></backup>'+more.replace('>5<','>7<')
        xml=('<score-partwise><part><measure number="1"><attributes><divisions>24</divisions>'
             '<staves>2</staves></attributes>'+first+'</measure><measure number="2">'
             '<attributes><divisions>48</divisions></attributes>'+more+'</measure></part></score-partwise>')
        (p/'score.musicxml').write_text(xml,encoding='utf8')
        return Score(p)

    def test_cross_voice_tie_export_undo(self):
        import mido
        from music.feedback import _midi
        with TemporaryDirectory() as tmp:
            p=Path(tmp)
            s=self.project(p)
            self.assertEqual(s.attack(1),0)
            from pianoplayer import Timeline
            for line in (Timeline(s),Timeline.printed(p/'score.musicxml')):
                self.assertEqual(sum(60 in f.attacks for f in line.frames),1)
            s.set_pitch(1,62)
            self.assertEqual([s.notes[k].midi for k in (0,1)],[62,62])
            s.travel()
            self.assertEqual([s.notes[k].midi for k in (0,1)],[60,60])
            base=mido.MidiFile(type=1,ticks_per_beat=480)
            for _ in range(3):base.add_track()
            base.save(p/'score.mid')
            count=_midi(p,s,dict(bars=[{'q':0},{'q':1}]),p/'output.mid')
            self.assertEqual(count,1)
            notes=list(mido.MidiFile(p/'output.mid').tracks[2])
            self.assertEqual([(n.type,n.time) for n in notes if not n.is_meta],[('note_on',0),('note_off',960)])

    def test_unresolved_and_noncontiguous_ties(self):
        with TemporaryDirectory() as tmp:
            for opts in (dict(ambiguous=True),dict(gap=True,voice='6')):
                s=self.project(Path(tmp),**opts)
                with self.assertRaises(ValueError):s._linked(s.notes[0])
                with self.assertRaises(ValueError):s.attack(1)


class SharedFiles(unittest.TestCase):
    def test_transient_read_lock(self):
        from engine import publish_file
        err=PermissionError()
        err.winerror=32
        with patch('engine.os.replace',side_effect=[err,err,None]) as move:
            publish_file('new','old')
            self.assertEqual(move.call_count,3)
        with patch('engine.os.replace',side_effect=PermissionError()) as move:
            with self.assertRaises(PermissionError):publish_file('new','old')
            self.assertEqual(move.call_count,1)


class Timing(unittest.TestCase):
    def example(self):
        q=np.arange(15)*.5
        onsets=q*.5
        q[6:]+=4.
        raw=SimpleNamespace(notes=np.column_stack((np.full(15,62),q,np.full(15,.5))),
                bar_lengths=np.full(3,4.),bar_starts=np.arange(3)*4.,keys=np.zeros(3),
                meters=['4/4']*3)
        return raw,onsets

    def test_gap_is_real_when_evidence_insufficient(self):
        for i in range(4):
            raw,y=self.example()
            if i==0:y[6:]+=2
            if i==1:raw.meters[-1]='3/4'
            if i==2:raw.keys[1]=1
            if i==3:raw.notes[5,2]=3
            self.assertFalse(_skip_bar(raw,y))
        raw,y=self.example()
        self.assertEqual(_skip_bar(raw,y),4)
        np.testing.assert_allclose(raw.notes[:,1],y*2)
        self.assertEqual(len(raw.bar_starts),2)

    def test_alternative_rejects_local_regression(self):
        raw=np.full(132,.08)
        candidate=np.full(132,.025)
        self.assertTrue(_accept(raw,candidate))
        self.assertFalse(_accept(raw,candidate[:-1]))
        self.assertFalse(_accept(raw,candidate+np.nan))
        candidate[24:48]=.105
        self.assertFalse(_accept(raw,candidate))


if __name__=='__main__':
    unittest.main()
