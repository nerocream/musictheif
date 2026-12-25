"""Check the optimized inference paths against the pinned library, including ties."""
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import unittest

import numpy as np
import torch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from music.intervals import accelerated,Decoder,paths,cpu_decisions,score_intervals,_digital_silence
from transkun.LayersTransformer import ScaledInnerProductIntervalScorer
from transkun.CRF.NeuralSemiCRFInterval import viterbiBackward


class FrameBuffers(unittest.TestCase):
    @unittest.skipUnless(torch.cuda.is_available(),'CUDA staging requires a CUDA device')
    def test_cuda_staging_matches_full_cpu_interpolation(self):
        from vision.pianolite import _batch_input,CLIP
        torch.set_num_threads(2)
        rng=np.random.default_rng(393)
        batch=[rng.integers(0,256,size=(CLIP,144,800),dtype=np.uint8) for _ in range(6)]
        for count in (1,3,6):
            clips=batch[:count]
            x=torch.from_numpy(np.stack(clips)).reshape(-1,1,144,800)
            f=torch.nn.functional
            x=f.interpolate(x.float().div_(255.),size=(144,792),mode='bilinear',
                            align_corners=False,antialias=True)
            x=f.pad(x,(9,9)).reshape(count,CLIP,1,144,810)
            self.assertTrue(torch.equal(x,_batch_input(clips,'cuda').cpu()))
            shared=[tuple(c) for c in clips]
            self.assertTrue(torch.equal(x,_batch_input(shared,'cuda').cpu()))
            self.assertTrue(torch.equal(x,_batch_input(clips,'cpu')))


    @unittest.skipUnless(torch.cuda.is_available(),'CUDA PianoLite requires a CUDA device')
    def test_low_ram_does_not_move_pianolite_thresholds(self):
        """The two shared windows must reproduce the same logits at low RAM."""
        from functools import partial
        import json
        from engine import setup
        from vision import pianolite as pl
        clip=ROOT/'tests/vision/samples/2024-04-08_22-49-18.mp4'
        if not clip.is_file():
            self.skipTest('optional PianoVAM sample is not present')
        corners=json.loads((clip.parent/'metadata.json').read_text(encoding='utf8'))[clip.stem]['corners']
        cal=dict(width=1920,height=1080,corners=corners)
        net=pl.load_model(setup('cuda'))
        def compare(tight):
            confirmation=[]
            with patch('vision.pianolite.memory_tight',return_value=tight), \
                    patch('vision.stream.memory_tight',return_value=tight), \
                    patch('vision.pianolite.frames',partial(pl.frames,limit=166)):
                a,b,mask=pl.infer(clip,cal,'cuda',net=net,emit=lambda _:None,
                                  confirmation=confirmation)
            self.assertEqual(len(a),166)
            self.assertTrue(mask.any())
            self.assertEqual(len(confirmation),1)
            return (a,b,mask,*confirmation[0])
        normal=compare(False)
        limited=compare(True)
        for first,second in zip(normal,limited):
            np.testing.assert_array_equal(first,second)


    @unittest.skipUnless(torch.cuda.is_available(),'CUDA is optional')
    def test_keyboard_pixels_and_camera_boundaries(self):
        from vision.cuda_keyboard import Projector
        from vision.video import Rectifier
        rng=np.random.default_rng(142)
        for bounds in (None,[13,33,597,334]):
            cal=dict(width=624,height=360,corners=[[-113,-20],[728,8],[710,310],[-21,350]],
                     crop=bounds,mask_px=[14,781] if bounds else None)
            rect=Rectifier(cal)
            try:
                gpu=Projector(rect)
            except OSError as e:
                self.skipTest(str(e))
            try:
                original=None
                for i in range(6):
                    source=rng.integers(0,256,(360,624),dtype=np.uint8)
                    if i==1:source.fill(255)
                    if i==2:source.fill(0)
                    expected=rect(source)
                    actual=gpu(source)
                    np.testing.assert_array_equal(actual,expected)
                    if original is None:
                        original=actual,expected
                    np.testing.assert_array_equal(*original)
                with self.assertRaises(ValueError):gpu(source[:,1:])
            finally:
                gpu.close()


class Intervals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        torch.set_num_threads(3)

    def same(self,device,calculate):
        gen=torch.Generator().manual_seed(42)
        for n in (2,3,7,19,32,67,128,183,381,691,1024):
            for label in ('float','ties','silent'):
                with self.subTest(size=n,mode=label,device=device):
                    count=1 if n==3 else 3 if n>=381 else 12
                    def draw(*shape):
                        x=torch.randn(shape,generator=gen)
                        if label=='ties':x=x.round()
                        if label=='silent':x.zero_()
                        return x.to(device)
                    scores=draw(count,n,n).permute(1,2,0)
                    skip=draw(n-1,count)
                    starts=[(i*3)%n for i in range(count)] if label!='silent' else None
                    expected=viterbiBackward(scores,skip,starts)
                    self.assertEqual(paths(calculate(scores,skip),starts),expected)
        # Exercise the same data layout as the production interval scorer.
        for n in (4,13,203):
            scorer=ScaledInnerProductIntervalScorer(16,expansionFactor=2).eval().to(device)
            ctx=torch.randn(2,4,n,16,generator=gen).to(device)
            with torch.inference_mode():
                reference=scorer(ctx)
                actual=score_intervals(scorer,ctx)
            for x,y in zip(reference,actual,strict=True):
                self.assertTrue(torch.equal(x,y))
            s,b=(x.flatten(-2,-1) for x in actual)
            self.assertEqual(paths(calculate(s,b),None),viterbiBackward(s,b,None))

    def test_cpu(self):
        self.same(torch.device('cpu'),cpu_decisions)

    @unittest.skipUnless(sys.platform=='win32' and torch.cuda.is_available(),'Windows CUDA only')
    def test_cuda(self):
        from music.cuda_intervals import Native
        device=torch.device('cuda',torch.cuda.current_device())
        try:
            calculate=Native(device)
        except OSError as e:
            self.skipTest(str(e))
        try:
            self.same(device,calculate)
            with self.assertRaises(ValueError):
                calculate(torch.ones(2,3,4,device=device),torch.zeros(1,4,device=device))
            with self.assertRaises(ValueError):
                calculate(torch.full((2,2,4),float('nan'),device=device),torch.zeros(1,4,device=device))
        finally:
            calculate.close()

    def test_fallback(self):
        crf=SimpleNamespace(score=torch.zeros(3,3,1),noiseScore=torch.zeros(2,1))
        d=Decoder()
        original=lambda **kw:[[(0,0)]]
        self.assertEqual(d.select(crf,original),original())
        self.assertEqual(d.stats['fallback'],'mismatch')
        with patch('music.intervals.cpu_decisions',side_effect=AssertionError):
            self.assertEqual(d.select(crf,original),original())
        d=Decoder()
        with patch('music.intervals.cpu_decisions',side_effect=RuntimeError):
            self.assertEqual(d.select(crf,original),original())
        self.assertEqual(d.stats['fallback'],'RuntimeError')
        with self.assertRaises(ValueError):
            paths(np.array([[0,2,0]],np.int32),None)

    def test_silence_without_threshold(self):
        x=torch.zeros(1,2,12,18)
        self.assertTrue(_digital_silence(x))
        x[0,1,-1,-1]=1.0/32768.
        self.assertFalse(_digital_silence(x))
        # Verify the exact empty-path contract on the pinned net at *all*
        # positions by following the reference skip path from the first frame.
        from engine import load_transkun
        from transkun.Util import makeFrame
        for device in (['cpu','cuda'] if torch.cuda.is_available() else ['cpu']):
            self._reference_silence(load_transkun(device),device,makeFrame)

    def _reference_silence(self,net,device,makeFrame):
        net.backbone.useGradientCheckpoint=False
        frames=makeFrame(torch.zeros(2,int(net.fs*net.segmentSizeInSecond),device=device),
                         net.hopSize,net.windowSize).unsqueeze(0)
        with torch.inference_mode():
            crf,ctx=net.processFramesBatch(frames)
            self.assertFalse(any(crf.decode()))
            del crf,ctx
            stats={}
            with accelerated(net,stats):
                notes,starts=net.transcribeFrames(frames)
            self.assertEqual(notes,[[]])
            self.assertFalse(any(starts))
            self.assertEqual(stats['silent'],1)

    def test_restore_on_failure(self):
        class Net:
            training=False
            useInnerProductScorer=True
            scorer=ScaledInnerProductIntervalScorer(16).eval()
            backbone=SimpleNamespace(useGradientCheckpoint=True)
            def processFramesBatch(self,x):
                return x
        model=Net()
        stats={}
        with self.assertRaisesRegex(ValueError,'test'):
            with accelerated(model,stats):
                self.assertFalse(model.backbone.useGradientCheckpoint)
                raise ValueError('test')
        self.assertTrue(model.backbone.useGradientCheckpoint)
        self.assertNotIn('forward',vars(model.scorer))
        self.assertNotIn('processFramesBatch',vars(model))
        self.assertEqual(stats['verified'],0)


if __name__=='__main__':unittest.main()
