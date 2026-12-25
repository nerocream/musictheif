"""Offline PDF and timing safeguards. No audio, network, model or user profile."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace as Obj
import unittest

import numpy as np
from pypdf import PdfWriter

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from completion import completion_notes
from music.audit import _pair,compare
from music.grid_review import _rephase,_accept
from reuse import signature
from scorepdf.capture import capture
from scorepdf.performance import _match


class Files(unittest.TestCase):
    def setUp(self):
        work=TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root=Path(work.name)
        self.source=self.root/'文件.PDF'

    def test_unusable(self):
        self.source.write_bytes(b'bad file')
        with self.assertRaisesRegex(ValueError,'无法打开'):
            capture(self.source,self.root,lambda msg: None)
        writer=PdfWriter()
        writer.add_blank_page(width=595,height=842)
        writer.write(self.source)
        with self.assertRaisesRegex(ValueError,'五线谱'):
            capture(self.source,self.root,lambda msg: None)
        writer.encrypt('test')
        writer.write(self.source)
        with self.assertRaisesRegex(ValueError,'密码'):
            capture(self.source,self.root,lambda msg: None)

    def test_signature(self):
        self.source.write_bytes(b'source')
        midi=self.root/'reference.mid'
        midi.write_bytes(b'first')
        def identity(fingers,reference=None):
            return signature(self.source,None,None,'pdf','test','cpu',False,False,
                             False,False,None,None,fingers=fingers,sheet=True,reference_midi=reference)
        self.assertNotEqual(identity(True),identity(False))
        self.assertNotEqual(identity(True),identity(True,midi))
        prior=identity(True,midi)
        midi.write_bytes(b'second')
        self.assertNotEqual(prior,identity(True,midi))

    def test_incompatible(self):
        from pipeline import process
        self.source.write_bytes(b'not a score')
        with self.assertRaisesRegex(ValueError,'配对视频'):
            process(self.source,base=self.root,video='missing')
        with self.assertRaisesRegex(ValueError,'演奏 MIDI'):
            process(self.source,base=self.root,reference_midi=self.source)
        media=self.root/'file.mkv'
        media.touch()
        with self.assertRaisesRegex(ValueError,'演奏 MIDI'):
            process(media,base=self.root,reference_midi='missing.mid')

    def test_completion_is_specific(self):
        sheet=dict(status='partial',stats=dict(skipped_pages=[dict(page=2)]),skipped=1,
                   performance=dict(status='skipped'),printed_bpm=93, fingers=0)
        info=dict(mode='pdf',status='complete',requested=dict(vision=True),scorevideo=sheet)
        notes=' '.join(completion_notes(info))
        for s in ('第 2 页','1 行','印刷指法','演奏 MIDI'):
            self.assertIn(s,notes)
        for s in ('演奏录像','画面','云端','视频','手部'):
            self.assertNotIn(s,notes)
        info['requested']['vision']=False
        sheet.update(status='ready',skipped=0,stats={},performance=dict(status='matched',measured_bpm=83),
                     printed_bpm=None)
        self.assertFalse(completion_notes(info))
        sheet['score']=dict(playback_check=dict(missing=1,extra=0,pedal_mismatch=True))
        self.assertEqual(len(completion_notes(info)),2)


class Pulse(unittest.TestCase):
    def raw(self):
        q=np.arange(80)*.5
        x=Obj(notes=np.column_stack((np.zeros(80),q)),keys=np.zeros(10),
              bar_starts=np.arange(10)*4.,bar_lengths=np.ones(10)*4,meters=[(4,4)]*10)
        return x,q,q*.4+.05

    def test_repeated_boundary(self):
        x,q,t=self.raw()
        x.notes[38:,1]-=4
        fix=_rephase(x,t)
        self.assertEqual(fix,dict(separated_bars=1,isolated_attacks=0))
        np.testing.assert_allclose(q,x.notes[:,1])
        self.assertEqual(len(x.bar_starts),11)

    def test_single(self):
        x,q,t=self.raw()
        x.notes[38,1]-=4
        self.assertEqual(_rephase(x,t)['isolated_attacks'],1)
        np.testing.assert_allclose(q,x.notes[:,1])

    def test_genuine_silence_and_meter(self):
        x,q,t=self.raw()
        t[40:]+=1.5
        self.assertIsNone(_rephase(x,t))
        np.testing.assert_equal(x.notes[:,1],q)
        x.notes[38:,1]-=4
        x.meters[4]=(3,4)
        self.assertIsNone(_rephase(x,t))

    def test_limits(self):
        old=np.full(100,.11)
        trial=np.full(100,.009)
        self.assertTrue(_accept(old,trial))
        trial[50]=.51
        self.assertFalse(_accept(old,trial))
        self.assertFalse(_accept(old,trial[:-1]))

    def test_one_to_one(self):
        missing,extra=_pair([(1,1),(1.025,1)],[(1.024,1)],.16)
        self.assertEqual(missing,[(1,1)])
        self.assertFalse(extra)

    def test_conflict_advisory(self):
        line=Obj(times=[0.,1.,2.],frames=[Obj(attacks={v}) for v in [1,3,1]],
                 pitches={},bars=[0.],numbers=['1'])
        data=[dict(onset_s=0.,midi=1),dict(onset_s=1.,midi=2),dict(onset_s=2.,midi=1)]
        audit,issues=compare(line,data,0.)
        self.assertEqual((audit['pitch_bars'],audit['unmatched'],audit['extra']),(1,1,1))
        self.assertTrue(issues and all('edit' not in row for row in issues))
        line.frames[1].attacks=set()
        self.assertEqual(compare(line,data,0.)[0]['gap_bars'],1)

    def test_wrong_match_rejected(self):
        # Incompatible numeric category IDs and no shared alignment anchors.
        with self.assertRaisesRegex(ValueError,'不够一致'):
            _match([(i*.2,1,i) for i in range(75)],[(i*.2,2,i) for i in range(75)])

    def test_audit_notice(self):
        meta=dict(mode='midi',status='complete',music=dict(timing_check=dict(
            status='ready',early=0,late=12,tracked=30,limit_ms=160,pitch_bars=1,gap_bars=2)))
        result=' '.join(completion_notes(meta))
        for text in ('12 次','160 毫秒','2 个小节','音高差异'):
            self.assertIn(text,result)


if __name__=='__main__':
    unittest.main()
