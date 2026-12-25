"""Offline contracts for platform URL parsing, alignment, safety and rendering."""
from pathlib import Path
import sys
import json
import tempfile
import os
import shutil
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import mido
import numpy as np

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'app'))
import links
from engine import bundle,MANIFEST,fingerprint
from fingering.mapping import map_notes
from fingering.writer import write_xml
from fusion.matching import match,performance
from fusion.alignment import align
from fusion.correction import apply_changes
from fusion.confidence import classify
from vision.calibration import validate,Unusable
from vision.pianolite import windows,predict,valid_ranges


class Links(unittest.TestCase):
    def test_youtube(self):
        for u in ['youtu.be/TestId00001?si=secret','m.youtube.com/watch?v=TestId00001&list=PL8',
                  'www.youtube.com/shorts/TestId00001?t=20','www.youtube.com/embed/TestId00001']:
            link=links.parse('https://'+u)
            self.assertEqual(link.url,'https://www.youtube.com/watch?v=TestId00001')
        self.assertIn('登录',links._explain('YouTube','Sign in to confirm you are not a bot'))
        self.assertNotIn('cookies',links._explain('YouTube','Sign in to confirm --cookies-from-browser'))

    def test_bili(self):
        x=links.parse('【钢琴曲】 https://m.bilibili.com/video/BV1Test00005?p=3&spm_id_from=xxx')
        self.assertEqual(x.url,'https://www.bilibili.com/video/BV1Test00005/?p=3')
        self.assertEqual(links.parse('http://bilibili.com/video/av1234').key,'av1234-P1')
        self.assertEqual(links.parse('www.bilibili.com/video/BV1Test00005/?p=3').url,x.url)
        self.assertEqual(links.parse('youtu.be/TestId00001').key,'TestId00001')
        self.assertIn('403',links._explain('YouTube','HTTP Error 403: Forbidden'))
        self.assertEqual(links.parse('【分享】 https://b23.tv/abcde1234？').site,'B站短链')
        # URL policy can be tested before the external tools are downloaded.
        with patch.object(links, 'executable', side_effect=lambda name: ROOT/'tools'/(name+'.exe')):
            args=links._command(x)
        self.assertEqual(args[-2:],['--',x.url])
        self.assertIn('--no-playlist',args)
        self.assertNotIn('--cookies-from-browser',args)
        self.assertIn('--ignore-config',args)

    def test_reject(self):
        for u in ['https://www.youtube.com/playlist?list=888','https://youtu.be@localhost/TestId00001',
                  'file:///C:/x','https://evil.example/video/BV1Test00005/',
                  'https://youtube.com.evil.example/watch?v=TestId00001',
                  'https://127.0.0.1','https://youtu.be:42/TestId00001',
                  'https://b23.tv/foo https://youtu.be/TestId00001',
                  'https://www.bilibili.com/video/BV1Test00005?p=0']:
            with self.subTest(url=u),self.assertRaises(ValueError): links.parse(u)

    url='https://youtu.be/TestId00002'

    def test_partial_and_interrupted_download(self):
        from sources import temporary_video
        def fail(link,temp,emit):
            (temp/'source.mkv').write_bytes(b'partial')
            raise RuntimeError('stopped')
        with tempfile.TemporaryDirectory(dir=ROOT/'tests/vision') as td,patch.dict(os.environ,SHIPU_JOB_TEMP=td):
            with patch('links._fetch',fail),self.assertRaises(RuntimeError):
                with temporary_video(self.url,lambda s:None): self.fail()
            self.assertEqual(list(Path(td).iterdir()),[])

    def test_release_on_success_failure_and_mismatch(self):
        from sources import temporary_video,can_fetch,verify_again
        original=ROOT/'tests/春日小练习.mp4'
        before=fingerprint(original)
        def fake(link,temp,emit):
            return shutil.copyfile(original,temp/'source.mkv'),'练习曲'
        with tempfile.TemporaryDirectory(dir=ROOT/'tests/vision') as td,patch.dict(os.environ,SHIPU_JOB_TEMP=td),patch('links._fetch',fake):
            with temporary_video(self.url,lambda s:None) as (clip,meta):
                self.assertTrue(clip.is_file() and clip!=original and meta['temporary'])
                self.assertTrue(can_fetch({'origin':meta}))
                self.assertTrue(meta['stream_sha256'])
                self.assertEqual(before,meta['sha256'])
                verify_again(clip,dict(meta,sha256='0'*64))
            self.assertFalse(clip.exists())
            with self.assertRaises(ValueError):
                with temporary_video(self.url,lambda s:None,verify={'sha256':'0'*64}): self.fail()
            with self.assertRaises(InterruptedError):
                with temporary_video(self.url,lambda s:None,verify=meta):
                    raise InterruptedError()
            self.assertEqual(list(Path(td).iterdir()),[])
        self.assertEqual(fingerprint(original),before)

    def test_local_copy_and_outside_path_never_deleted(self):
        from sources import temporary_video,can_fetch
        original=ROOT/'tests/春日小练习.mp4'
        before=fingerprint(original)
        with patch('links._fetch',side_effect=AssertionError):
            with temporary_video(self.url,lambda s:None,local=original) as (path,meta):
                self.assertEqual(path,original)
                self.assertFalse(can_fetch({'origin':meta}))
                self.assertEqual(meta['method'],'local')
        with self.assertRaises(ValueError):
            with temporary_video(self.url,lambda s:None,fetch=lambda *a,**k:(original,{})): self.fail()
        self.assertEqual(fingerprint(original),before)


class Vision(unittest.TestCase):
    def test_hashes(self):
        for key in ('pianolite','pianolite_code','keynet'):
            key0=next(iter(MANIFEST[key]['files']))
            with patch.dict(MANIFEST[key]['files'],{key0:'0'*64}),self.assertRaises(ValueError):
                bundle(key)

    def test_bad_corners(self):
        params=dict(width=1280,height=720,corners=[[60,200],[1210,200],[1210,337],[60,337]])
        self.assertTrue(validate(params,(1280,720)))
        with self.assertRaises(Unusable): validate(params,(1920,1080))
        params['corners'][2][0]=-1
        with self.assertRaises(Unusable): validate(params,(1280,720))

    def test_window_tail(self):
        for n in [25,26,45,46,47,99,270]:
            clips=list(windows(range(n)))
            starts=list(range(0,n-24,21))
            if starts[-1]!=n-25: starts.append(n-25)
            self.assertEqual([a for a,_ in clips],starts)
            for a,data in clips:
                self.assertEqual(data.tolist(),list(range(a,a+25)))
            def mock(net,batch,device):
                v=np.array(batch)[:,:,None,None]+np.array(batch)[:,0,None,None,None]
                return np.broadcast_to(v,(len(batch),25,4,88)),np.broadcast_to(v,(len(batch),25,88,11))
            with patch('vision.pianolite._forward',mock):
                p,f=predict(range(n),None,'cpu',batch_size=2)
            target=[np.mean([a+i for a in starts if a<=i<a+25]) for i in range(n)]
            np.testing.assert_allclose(p[:,0,0],target)
            np.testing.assert_allclose(f[:,0,0],target)
        with self.assertRaises(Unusable): list(windows(range(12)))
        self.assertEqual(valid_ranges([False,True,True,False,True]),[[.04,.12],[.16,.2]])

    def test_sync(self):
        rng=np.random.default_rng(42)
        aa=[dict(input_id=j,midi=int(rng.integers(41,80)),onset_s=.45*j) for j in range(180)]
        vv=[dict(id=j,midi=a['midi'],onset_s=a['onset_s']*1.001+.42,visible=True) for j,a in enumerate(aa)]
        good=np.ones(2300,bool)
        good[500:650]=False
        for v in vv:
            v['visible']=bool(good[round(v['onset_s']*25)])
        info,pairs,trusted=align(aa,vv,good)
        self.assertAlmostEqual(info['shift_s'],.42,places=3)
        self.assertAlmostEqual(info['rate'],1.001,places=4)
        self.assertNotIn(49,trusted)
        self.assertIn(100,trusted)
        with self.assertRaises(Unusable):
            align(aa,[dict(v,midi=v['midi']+12) for v in vv],good)
        with self.assertRaises(Unusable): align(aa,vv,~np.ones(2300,bool))

    def test_same_key(self):
        a=[dict(input_id=i,onset_s=t,midi=63) for i,t in enumerate([0,.06,.12])]
        v=[dict(id=i,onset_s=t,midi=63,visible=True) for i,t in enumerate([.031,.1199])]
        pairs=match(a,v)
        self.assertEqual([(x['input_id'],y['id']) for x,y,r in pairs],[(1,0),(2,1)])
        self.assertFalse(match([a[0],a[0]],v))

    def test_unknown_and_chord(self):
        p=np.ones((25,4,88),np.float32)
        f=np.zeros((25,88,11))
        f[:,:,1]=.12
        f[:,:,0]=.88
        good=np.ones(25,bool)
        aa=[dict(input_id=i,midi=60+i,onset_s=.24) for i in range(2)]
        def run():
            return classify(aa,[],{0,1},dict(shift_s=0,rate=1),p,f,good)
        self.assertFalse(any(row['hand'] for row in run()))
        f[:,:,0]=.04
        f[:,:,1]=.96
        self.assertTrue(all(row['reason']=='collision' and row['finger'] is None for row in run()))
        f[:,:,1:3]=.48
        self.assertTrue(all(row['hand']=='L' and row['finger'] is None for row in run()))


class Notation(unittest.TestCase):
    def test_ties_chord_and_grace(self):
        def n(pitch,other=''):
            return f'<note>{other}<pitch><step>{pitch}</step><octave>4</octave></pitch><staff>1</staff></note>'
        body=(n('D','<grace/>')+n('C','<tie type="start"/>')+n('E','<chord/>')+
              n('C','<tie type="stop"/>')+n('C'))
        with tempfile.TemporaryDirectory(dir=ROOT/'tests/vision') as work:
            base=Path(work)
            (base/'analysis').mkdir()
            xml=base/'score.musicxml'
            xml.write_text('<score-partwise><part><measure number="1">'+body+'</measure></part></score-partwise>')
            a=[dict(input_id=i,midi=p,onset_s=t) for i,(p,t) in enumerate([(60,0),(64,0),(60,1)])]
            (base/'analysis/notes.json').write_text(json.dumps([dict(input_id=r['input_id'],pitch=r['midi']) for r in a]))
            plan=[(0,60,True,0),(1,64,True,0),(0,60,False,0),(2,60,True,1)]
            result=map_notes(base,plan,a)
            self.assertEqual([result[i]['xml_index'] for i in range(3)],[1,2,4])
            rows=[dict(r,score=result[i]) for i,r in enumerate(a)]
            write_xml(xml,base/'copy.xml',rows,{'0':'L1','1':'R3','2':'R2'},draft=False)
            ns=ET.parse(base/'copy.xml').findall('.//note')
            self.assertEqual([n.findtext('.//fingering') for n in ns],[None,'1','3',None,'2'])
            with self.assertRaises(ValueError): map_notes(base,plan[:-1],a)

    def test_midi_edits(self):
        src=ROOT/'tests/春日小练习.mid'
        rows=performance(src)
        first=rows[0]
        changes=[dict(first,id=0,kind='early_release',proposed_end=(first['onset_s']+first['offset_s'])/2),
                 dict(rows[4],id=1,kind='audio_only'),
                 dict(id=2,kind='visual_only',midi=26,velocity=42,onset_s=.12,offset_s=.3)]
        report=dict(midi_sha256=fingerprint(src),notes=rows,differences=changes)
        def controls(file):
            ticks=0
            out=[]
            for m in mido.MidiFile(file).merged_track:
                ticks+=m.time
                if m.type=='control_change' or m.type=='set_tempo':
                    out.append((ticks,m.copy(time=0)))
            return out
        with tempfile.TemporaryDirectory(dir=ROOT/'tests/vision') as work:
            dest=Path(work)/'assisted.mid'
            apply_changes(src,dest,report,{'0','1','2'})
            notes=performance(dest)
            self.assertEqual(len(notes),len(rows))
            self.assertAlmostEqual(notes[0]['offset_s'],changes[0]['proposed_end'],places=2)
            self.assertTrue(any(n['midi']==26 and n['velocity']==42 for n in notes))
            self.assertEqual(controls(src),controls(dest))
            self.assertEqual(fingerprint(src),report['midi_sha256'])


if __name__=='__main__':
    unittest.main(verbosity=2)
