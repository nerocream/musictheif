"""Local performance safeguards. No network, user profiles or remote model required."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
import os
import subprocess
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from engine import executable,NO_WINDOW
from pipeline import process
from reuse import signature,stream_identity,find
from sources import stream_hash
from vision.stream import capacity,ordered,ahead


class Frames(unittest.TestCase):
    def test_projection_retries_exact_frame(self):
        from vision.stream import projected
        class Rect:
            identity=False
            size=(1500,1000)
            def __call__(self,n):return n*2
        for fail in ('setup','first','later','error','none'):
            class Approx:
                closed=False
                def __init__(self,rect):
                    if fail=='setup':
                        raise OSError()
                def __call__(self,n):
                    if fail=='error' and n==41:
                        raise RuntimeError()
                    wrong=(fail=='first' and n==0) or (fail=='later' and n==256)
                    return 2*n+int(wrong)
                def close(self):Approx.closed=True
            stats=dict(verified=0,cuda_frames=0)
            with patch('vision.stream._cuda_projector',Approx):
                result=list(projected(range(279),Rect(),'cuda',lambda p:p+3,stats))
            self.assertEqual(result,[i*2+3 for i in range(279)])
            self.assertEqual(Approx.closed,fail!='setup')
            self.assertEqual(stats['cuda_frames'],{'setup':0,'first':0,'error':41,'later':256,'none':279}[fail])
            self.assertEqual(bool(stats.get('fallback')),fail!='none')

    def test_cpu_projection_does_not_import_gpu(self):
        from vision.stream import projected
        class Rect:
            identity=True
            def __call__(self,n):return n
        with patch('vision.stream._cuda_projector',side_effect=AssertionError):
            self.assertEqual(list(projected(range(3),Rect(),'cuda')),[0,1,2])
            self.assertEqual(list(projected(range(3),Rect(),'cpu')),[0,1,2])

    def test_presentation_order(self):
        def process_frame(i):
            return (i,17*i)
        for n in (1,3,7):
            inputs=ordered(range(233),process_frame,n,n*2)
            with ahead(inputs,3) as stream:
                self.assertEqual(list(stream),[process_frame(i) for i in range(233)])
        workers,frames=capacity(SimpleNamespace(size=(7680,4320),identity=False),'cuda')
        self.assertLessEqual(frames*7680*4320,64<<20)
        self.assertLessEqual(workers,frames)

    def test_cancel_and_exception(self):
        calls=[]
        with ahead(ordered(range(1000000),calls.append,4,6),2) as it:
            next(it)
        self.assertLess(len(calls),25)
        with self.assertRaises(ZeroDivisionError):
            with ahead(ordered(range(10),lambda i:1/(5-i),3,5),1) as it:
                list(it)


class Reuse(unittest.TestCase):
    def test_fresh_when_changed_preserves_drafts(self):
        # Only the routing is tested here. An isolated integration job validates
        # real rendering and per-note checksums separately.
        def render(folder,emit,*,include_midi=False):
            self.assertTrue(include_midi)
            for ext in ('pdf','mscz','mid'):
                (folder/('score.'+ext)).write_bytes(b'example')
            return dict(bars=1,pdf_pages=1)
        with TemporaryDirectory() as temp,patch('pipeline.render',render):
            root=Path(temp).resolve()
            source=root/'test.musicxml'
            source.write_bytes(b'<score-partwise/>')
            def run(**kw):
                return process(source,base=root/'out',cloud=False,emit=lambda _:None,**kw)
            first=run()
            edits=first/'editing/decisions.json'
            edits.parent.mkdir()
            edits.write_bytes(b'draft')
            self.assertEqual(first,run())
            self.assertEqual(edits.read_bytes(),b'draft')
            (first/'score.mscz').write_bytes(b'edited externally')
            second=run()
            self.assertNotEqual(first,second)
            self.assertEqual((first/'score.mscz').read_bytes(),b'edited externally')
            self.assertNotEqual(run(title='Other title'),second)
            self.assertNotEqual(run(reuse=False),second)
            source.write_bytes(b'<score-partwise version="4.0"/>')
            self.assertNotEqual(run(),second)
            self.assertEqual(edits.read_bytes(),b'draft')

    def test_opaque_or_changed_options_do_not_share(self):
        src=ROOT/'tests/春日小练习.mp4'
        settings=dict(src=src,origin=None,visual=src,mode='media',title='check',device='cpu',
                      compare=True,feedback=True,cloud=False,cloud_music=False,calibration=None,offset=None)
        key=signature(**settings)
        self.assertIsNotNone(key)
        for option,value in [('cloud_music',True),('compare',False),('feedback',False),
                             ('device','cuda'),('title','Other'),('cloud','refresh'),
                             ('visual',None),('calibration',Path('sample')),('offset',.5)]:
            self.assertNotEqual(key,signature(**{**settings,option:value}))

    def test_same_picture_different_sound_or_time(self):
        ff=executable('ffmpeg')
        src=ROOT/'tests/春日小练习.mp4'
        with TemporaryDirectory() as temp:
            def save(name,offset,change=False):
                dst=Path(temp)/(name+'.mkv')
                subprocess.run([ff,'-nostdin','-v','error','-i',src,'-itsoffset',str(offset),'-i',src,
                                '-map','0:V:0','-map','1:a:0','-c:v','copy','-t','2',
                                *(['-af','volume=0.25','-c:a','aac'] if change else ['-c:a','copy']),dst],
                               check=True,creationflags=NO_WINDOW)
                return stream_hash(dst),stream_identity(dst)
            a=save('a',0)
            self.assertTrue(a[0] and a[1])
            self.assertEqual(a,save('remux',0))
            for b in (save('offset',.125),save('audio',0,True)):
                self.assertEqual(a[0],b[0])
                self.assertNotEqual(a[1],b[1])


class Decoder(unittest.TestCase):
    def test_choices_match_bundled_codec(self):
        import torch
        from duet.codec import Codec
        from duet.model import DuETModel
        from music.decoder import Constraints
        model=SimpleNamespace(codec=Codec(),bos_embedding=torch.tensor(0.))
        choose=Constraints(model)
        gen=torch.Generator().manual_seed(719)
        for anchor in (0,1,2,17,80):
            logits=[torch.randn(1,31,n,generator=gen) for n in model.codec.sizes]
            expected=torch.stack([DuETModel.constrain(model,[x[:,i:i+1] for x in logits],anchor)
                                  for i in range(31)])
            self.assertTrue(torch.equal(choose(logits,anchor),expected))


if __name__=='__main__':
    unittest.main()
