"""Regression tests based on local reference MIDI. No generated audio or network."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'app'),str(ROOT/'tests/vision')]
from waterfall_fixture import draw,reference
from waterfall.geometry import locate,manual_board
from waterfall.tracker import Lines,extract
from waterfall.alignment import assign,comparison
from waterfall.workflow import write_midi
from vision.scene import inspect_video
from vision.video import timed_frames,media_info,in_hand_range
from fusion.matching import match
from reuse import signature,stream_identity
from links import _probe


class Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=TemporaryDirectory(dir=ROOT/'.build',prefix='test-bars-')
        cls.path=Path(cls.temp.name)
        cls.full=cls.path/'full.mkv'
        cls.clipped=cls.path/'clipped.mkv'
        cls.ref=draw(cls.full,duration=10,fps=60,width=832,vfr=True,glow=True,mirror=True)
        cls.crop_ref=draw(cls.clipped,duration=10,fps=24,width=784,mono=True,partial=True,score=True)
        cls.scene=inspect_video(cls.full,fingers=False)
        cls.small=inspect_video(cls.clipped,fingers=False)
        cls.rows=extract(cls.full,cls.scene,lambda _:None)[0][0]
        cls.partial=extract(cls.clipped,cls.small,lambda _:None)[0][0]
        cls.board=cls.scene.boards[0][2]
        cls.cropped=cls.small.boards[0][2]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_pts(self):
        with timed_frames(self.full,(832,468),band=(100,135),limit=25) as stream:
            pairs=list(stream)
        times=[t for t,frame in pairs]
        assert len(times)==25 and all(p.shape==(35,832,3) for t,p in pairs)
        assert min(np.diff(times))>0 and max(np.diff(times))>min(np.diff(times))*1.7
        with timed_frames(self.full,(832,468),start=times[8]-.005,limit=1) as stream:
            self.assertAlmostEqual(next(stream)[0],times[8],delta=.001)
        with timed_frames(ROOT/'tests/春日小练习.mp4',(640,240),limit=1) as stream:
            self.assertAlmostEqual(next(stream)[0],.25,delta=.001)

    def test_silent(self):
        assert media_info(self.full)['has_audio'] is False
        _probe(self.full)
        with self.assertRaises(ValueError):_probe(self.full,audio_only=True)
        assert stream_identity(self.full)

    def test_no_hand_runtime_if_disabled(self):
        with patch('vision.scene._probe_hands',side_effect=AssertionError):
            scene=inspect_video(self.full,fingers=False)
        assert scene.info['hands']['status']=='off'
        assert scene.boards

    def test_negative(self):
        assert locate(np.zeros((480,720,3),np.uint8)) is None
        scene=inspect_video(ROOT/'tests/春日小练习.mp4',fingers=True)
        assert scene.info['hands']['status']=='absent' and not scene.boards

    def test_fixed(self):
        assert self.board.sign==-1 and self.board.origin is not None
        events,info=assign(self.board,self.rows,[])
        assert info['status']=='visual'
        pairs=match(self.ref,events,limit=.05)
        assert 2*len(pairs)/(len(events)+len(self.ref))>=.98
        assert np.median([abs(r) for _,_,r in pairs])<.03

    def test_crop(self):
        assert self.cropped.origin is None
        assert assign(self.cropped,self.partial,[])[1]['status']=='uncertain'
        events,info=assign(self.cropped,self.partial,self.crop_ref)
        assert info['status']=='aligned'
        assert len(match(self.crop_ref,events,limit=.05))>=.97*len(self.crop_ref)
        unrelated=reference(next((ROOT/'tests/vision/samples').glob('2024-04*.mid')))
        assert assign(self.cropped,self.partial,unrelated)[1]['status']=='uncertain'

    def test_manual(self):
        opt=dict(low=36,high=96,line=.78,left=0.,right=1.)
        for reverse in (False,True):
            board=manual_board((960,540),dict(opt,mirror=reverse))
            pitches=[board.origin+board.sign*lane for x,lane in board.lanes()]
            assert pitches==list(range(36,97))[::(-1 if reverse else 1)]
        for changes in (dict(low=37),dict(high=24),dict(line=0.),dict(right=1.01),dict(left=.95)):
            with self.assertRaises(ValueError):manual_board((960,540),dict(opt,**changes))

    def test_mismatch(self):
        unrelated=reference(next((ROOT/'tests/vision/samples').glob('2024-04*.mid')))
        events,info=assign(self.board,self.rows,unrelated)
        assert info['status']=='mismatch' and events
        assert not any(comparison(events,unrelated).values())

    def test_proposals_and_silence(self):
        ref=self.ref[:12]+self.ref[13:]
        events,info=assign(self.board,self.rows,ref)
        assert info['status']=='aligned'
        proof=comparison(events,ref)
        assert any(r['midi']==self.ref[12]['midi'] and abs(r['onset_s']-self.ref[12]['onset_s'])<.05
                   for r in proof['additions'])
        midi=self.path/'performance.mid'
        write_midi(events,midi)
        restored=reference(midi)
        assert len(restored)==len(events)
        assert min(r['onset_s'] for r in restored)>.65
        assert len(match(restored,events,limit=.001))==len(events)

    def test_motion_control(self):
        tracks=Lines(self.board,self.scene.samples,0,None,[])
        with timed_frames(self.full,(self.board.width,self.board.height),limit=1) as stream:
            _,image=next(stream)
        for k in range(20):tracks.scan(image,0,k/30,k)
        assert not tracks.finish()[0]

    def test_banner(self):
        board=self.board
        a=board.line-round(board.step*3.22)
        b=board.line-round(board.step*1.73)
        def obstruct(frame):
            frame=frame.copy()
            frame[a:b,board.width//5:4*board.width//5]=220
            return frame
        samples=[(t,obstruct(pic)) for t,pic in self.scene.samples]
        tracks=Lines(board,samples,0,None,[])
        assert all(y<a or y>=b for y in tracks.rows)
        with timed_frames(self.full,(board.width,board.height)) as stream:
            for i,(t,pic) in enumerate(stream):
                tracks.scan(obstruct(pic),0,t,i)
        rows,stats=tracks.finish()
        events=assign(board,rows,[])[0]
        assert stats['scan_rows']==tracks.rows.tolist()
        assert len(match(self.ref,events,limit=.05))>=.96*len(self.ref)

    def test_score_mask(self):
        regions=[dict(start_s=0.,end_s=20.,box=[0.,0.,1.,1.],confidence=1.)]
        tracks=Lines(self.board,self.scene.samples,0,None,regions)
        with timed_frames(self.full,(self.board.width,self.board.height)) as stream:
            for i,(t,pic) in enumerate(stream):
                tracks.scan(pic,0,t,i)
        assert not tracks.finish()[0]

    def test_hand_ranges(self):
        valid=[[0.,3.1],[9.,17.1]]
        assert in_hand_range(valid,2.) and in_hand_range(valid,9.)
        assert not in_hand_range(valid,3.1) and not in_hand_range(valid,6.9)
        assert in_hand_range([],11.) and in_hand_range(None,231.)

    def test_identity(self):
        def key(f,b,opt=None):
            return signature(self.full,None,self.full,'media','sample','cpu',True,True,False,
                             False,None,None,fingers=f,bars=b,bar_calibration=opt)
        keys={key(False,True),key(True,False),key(True,True),key(False,True,dict(low=21))}
        assert len(keys)==4 and None not in keys


if __name__=='__main__':
    unittest.main()
