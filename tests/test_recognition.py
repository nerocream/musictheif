"""Local numerical, precision and isolation checks for the recognition pipeline."""
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Barrier,Event
from types import SimpleNamespace as Obj
from unittest.mock import patch

import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from music import ending,intervals,native,reattack,strikes
from music.tempo import Clock
from music.timeline import Timeline
from scorevideo import printing,reader,workflow
from waterfall import alignment,tracker


class Inference(unittest.TestCase):
    def test_four_axis_projection_and_original_fallback(self):
        import torch
        from transkun.LayersTransformer import MultiHeadAttentionKernel
        gen=torch.Generator().manual_seed(192)
        layer=MultiHeadAttentionKernel(24,4,kernel=None,hiddenFactor=1.5).eval()
        x=torch.randn(2,3,9,24,generator=gen)
        k=torch.randn(2,3,7,24,generator=gen)
        with torch.inference_mode():
            for q,key,value in [(x,None,None),(x,k,k.clone()),(x[0],k[0],None)]:
                expected=layer(q,key,value)
                actual=intervals._batched_attention(layer,q,key,value)
                torch.testing.assert_close(expected,actual,rtol=1e-4,atol=2e-6)
        with patch.object(type(layer),'forward',return_value='original'):
            self.assertEqual(intervals._batched_attention(layer,x),'original')
            with torch.inference_mode():
                self.assertEqual(intervals._batched_attention(layer,x,k[:1]),'original')

    def test_budget_restored_on_interrupt(self):
        import torch
        from compute import audio_threads
        calls=[]
        with patch('compute.cores',return_value=24),patch.object(torch,'get_num_threads',return_value=3), \
                patch.object(torch,'set_num_threads',side_effect=calls.append):
            with self.assertRaises(KeyboardInterrupt):
                with audio_threads('cpu'):
                    raise KeyboardInterrupt()
            self.assertEqual(calls,[6,3])
            with audio_threads('cuda'):pass
            with patch('compute.cores',return_value=4),audio_threads('cpu'):pass
            with patch.object(torch,'get_num_threads',return_value=1),audio_threads('cpu'):pass
            self.assertEqual(calls,[6,3])


class VisualAlignment(unittest.TestCase):
    def test_contrast_and_borders(self):
        data=np.random.default_rng(413).integers(0,256,(4,250,3),dtype=np.uint8)
        data[:,:4]=[[50,50,50],[50,51,0],[51,0,0],[0,0,51]]
        for threshold in (0,36,50,55,255):
            np.testing.assert_array_equal(tracker._contrast(data,threshold)!=0,
                                          data.max(axis=-1)>threshold)

    def setUp(self):
        self.board=Obj(origin=24,sign=1,manual=False)
        self.audio=[]
        self.rows=[]
        # The true signal occupies a third of the picture. Adjacent falling
        # debris cannot be allowed to add notes or authorize an octave.
        rng=np.random.default_rng(405)
        for i in range(160):
            t=i*.20
            lane=int(rng.integers(12,55))
            self.audio.append(dict(input_id=i,midi=24+lane,onset_s=t,offset_s=t+.14,velocity=65))
            for dx,lines in ((0,4),(1,2),(-3,3)):
                self.rows.append(dict(lane=lane+dx,onset_s=t+.1,offset_s=t+.24,first_frame=i,
                                      lines=lines,visible=True,reliable=lines>=3))
    def test_confirm_only_and_no_input_mutation(self):
        # One visually strong but unrecorded event must not become a proposal.
        rows=self.rows[:]
        rows.insert(75,dict(rows[72],lane=61,onset_s=5.02,offset_s=5.22))
        out,meta=alignment.assign(self.board,rows,self.audio)
        self.assertEqual(meta['method'],'four_lines')
        self.assertGreater(meta['held_out_matched'],45)
        self.assertAlmostEqual(meta['shift_s'],.1,places=4)
        self.assertTrue(all('input_id' in x for x in out if x['trusted']))
        self.assertFalse(any('midi' in r for r in rows))
        proof=alignment.comparison(out,self.audio)
        self.assertGreater(len(proof['confirmed']),130)
        self.assertFalse(proof['additions'] or proof['repeats'])
        crop=Obj(origin=None,sign=1,manual=False)
        self.assertEqual(alignment.assign(crop,rows,self.audio)[1]['origin'],24)
        self.assertEqual(alignment.assign(crop,rows,[])[1]['status'],'uncertain')
        self.assertEqual(alignment.assign(self.board,rows,[])[1]['status'],'visual')
        self.board.manual=True
        self.assertEqual(alignment.assign(self.board,rows,self.audio)[1]['status'],'mismatch')

    def test_wrong_clock_held_out_and_ambiguous_keyboard(self):
        wrong=[dict(r,lane=r['lane']+7) if int((r['onset_s']-.1)/3)%2 else r for r in self.rows]
        self.assertEqual(alignment.assign(self.board,wrong,self.audio)[1]['status'],'mismatch')
        self.assertEqual(alignment.assign(self.board,self.rows,self.audio,hint=3.)[1]['status'],'mismatch')
        self.assertEqual(alignment.assign(self.board,self.rows[:100],self.audio)[1]['status'],'mismatch')
        both=self.audio+[dict(n,midi=n['midi']+12,input_id=i+len(self.audio)) for i,n in enumerate(self.audio)]
        self.assertEqual(alignment.assign(Obj(origin=None),self.rows,both)[1]['status'],'uncertain')


class MeasuredTiming(unittest.TestCase):
    def study(self):
        notes=[];evidence=[]
        for b in range(3):
            bar=Obj(start=4.*b,meter=(4,4),divisions=480)
            for p,lag in [(60,0.),(67,.008),(64,.074)]:
                t=2*b+.5+lag
                ev=dict(midi=p,onset_s=t,offset_s=t+.4)
                notes.append(Obj(uid=len(notes),element=ET.Element('note'),bar=bar,staff=2,voice='5',
                                 length=1.,quarter=4.*b+1,pitch=p,event=ev))
                evidence.append(dict(ev,primary=True,second=True,second_onset=t+.002,supported=True))
        return Obj(attacks=notes),Clock(np.array([0.,12.]),np.array([0.,6.]),'adaptive',[]),dict(notes=evidence)

    def test_recurring_inner_note_only(self):
        score,clock,data=self.study()
        changes=strikes.proposals(score,clock,data)
        self.assertEqual(len(changes),9)
        self.assertEqual([i for i,t in changes.items()if t],[2,5,8])
        self.assertAlmostEqual(changes[2],.074*2*480)
        self.assertFalse(strikes.proposals(score,clock))
        clock.method='midi'
        self.assertFalse(strikes.proposals(score,clock,data))

    def test_single_observation_or_other_articulation_protected(self):
        for change in (dict(second=False),dict(second_onset=1.),dict(supported=False),dict(issue='octave')):
            score,clock,data=self.study()
            data['notes'][2].update(change)
            self.assertFalse(strikes.proposals(score,clock,data))
        score,clock,data=self.study()
        ET.SubElement(score.attacks[8].element,'tie',type='start')
        self.assertFalse(strikes.proposals(score,clock,data))
        score,clock,data=self.study()
        score.attacks[7].event['offset_s']=4.51
        self.assertFalse(strikes.proposals(score,clock,data))


    def test_early_member_needs_every_witness_and_no_key_overlap(self):
        score,clock,data=self.study()
        score.attacks=score.attacks[:3]
        clock.seconds=np.array([0.,12.])
        for n,t in zip(score.attacks,(.805,1.,1.007)):
            n.event.update(onset_s=t,offset_s=t+.45)
            data['notes'][n.uid].update(n.event,second_onset=t)
        offsets=strikes.proposals(score,clock,data)
        self.assertAlmostEqual(offsets[0],-.195*480)
        self.assertEqual([offsets[k] for k in (1,2)],[0.,0.])
        data['notes'][1]['supported']=False
        self.assertFalse(strikes.proposals(score,clock,data))
        data['notes'][1]['supported']=True
        score.attacks.append(Obj(**{**vars(score.attacks[0]),'quarter':0.,'uid':3}))
        self.assertFalse(strikes.proposals(score,clock,data))


class RepeatedKey(unittest.TestCase):
    def setUp(self):
        xml=b"""<score-partwise><part><measure number="1">
        <attributes><divisions>24</divisions><time><beats>4</beats><beat-type>4</beat-type></time></attributes>
        <direction><sound tempo="60"/></direction>
        <note><rest/><duration>24</duration><voice>1</voice><type>quarter</type></note>
        <direction><sound tempo="120"/></direction>
        <note><pitch><step>C</step><octave>4</octave></pitch>
        <duration>48</duration><voice>1</voice><type>half</type><staff>1</staff></note>
        <note><chord/><pitch><step>E</step><octave>4</octave></pitch>
        <duration>48</duration><voice>1</voice><type>half</type><staff>1</staff></note>
        <note><rest/><duration>24</duration><voice>1</voice><type>quarter</type></note>
        </measure></part></score-partwise>"""
        events=[];self.rows=[];self.data={'notes':[]}
        for i,(key,t,z) in enumerate([(60,.93,1.035),(60,1.045,1.44),(64,1.06,1.7)]):
            e=dict(input_id=i,midi=key,onset_s=t,offset_s=z,velocity=65)
            events.append(e)
            self.rows.append(dict(input_id=i,pitch=key,row=[0]*11,bar=1))
            self.data['notes'].append(dict(e,primary=True,second=True,supported=True,second_onset=t))
        self.layout=[(0,60,True,.93),(2,64,True,1.06)]
        self.score=Timeline(BytesIO(xml),self.layout,events)
        self.clock=Clock(np.array([0.,1.,4.]),np.array([0.,1.,2.5]),'adaptive',[])

    def attempt(self):
        return reattack.restore(self.score,self.clock,self.layout,self.rows,self.data)

    def test_rebind_and_native_timing_across_tempo_change(self):
        trial,layout,offsets,graces=self.attempt()
        self.assertEqual(graces,{0:(1,1)})
        self.assertEqual(self.layout[0][0],0)
        self.assertIsNone(self.score.tree.find('.//grace'))
        self.assertEqual(layout[0],(1,60,True,1.045))
        self.assertEqual(set(trial.by_id),{1,2})
        self.assertEqual(set(offsets),{1,2})
        strikes.attach(trial,offsets)
        bar=ET.fromstring('<Measure><voice><Chord><durationType>eighth</durationType>'
                '<acciaccatura/><Note><pitch>60</pitch><Events><Event><len>0</len></Event></Events>'
                '</Note></Chord><Chord><Note><pitch>60</pitch></Note><Note><pitch>64</pitch></Note>'
                '</Chord></voice></Measure>')
        self.assertEqual(native._patch_chords(trial.tree.getroot(),[[bar]]),2)
        # 70 ms early at 60 bpm = .07 quarters, not .14 at 120 bpm.
        self.assertEqual(bar.findtext('voice/Chord/Note/Events/Event/ontime'),'215')
        self.assertEqual(bar.findall('voice/Chord')[1].findtext('Note/Events/Event/ontime'),'45')

    def test_incomplete_evidence_overlap_and_ambiguity(self):
        for change in [dict(primary=False),dict(second=False),dict(supported=False),dict(issue='octave'),
                       dict(second_onset=.95)]:
            with patch.dict(self.data['notes'][0],change):
                self.assertIsNone(self.attempt())
        with patch.dict(self.score.audio[0],offset_s=1.05):
            self.assertIsNone(self.attempt())
        with patch.dict(self.rows[1],row=[1]+[0]*10):
            self.assertIsNone(self.attempt())
        self.clock.method='midi'
        self.assertIsNone(self.attempt())
        self.clock.method='adaptive'
        ET.SubElement(self.score.attacks[1].element,'tie',type='start')
        self.assertIsNone(self.attempt())

    def test_distinguish_measured_hold_from_other_staff_terminal(self):
        root=ET.fromstring('<score-partwise><part><measure>'
            '<note><staff>1</staff><notations><fermata/></notations></note>'
            '<note><staff>2</staff><notations><fermata id="shipu-measured-6"/></notations></note>'
            '</measure></part></score-partwise>')
        staves=[[ET.fromstring('<Measure><voice><Fermata/></voice></Measure>')]for _ in range(2)]
        self.assertEqual(native._patch_holds(root,staves),1)
        self.assertIsNone(staves[0][0].find('.//Fermata/timeStretch'))
        self.assertEqual(staves[1][0].findtext('.//Fermata/timeStretch'),'1')
        root.findall('.//staff')[1].text='1'
        self.assertEqual(native._patch_holds(root,staves),0)


class ClosingChord(unittest.TestCase):
    def setUp(self):
        bar=ET.Element('measure')
        notes=[];audio=[];proof=[]
        for i,(p,q,t,z) in enumerate([(62,3.5,1.8,2.35),(48,4.,2.4,6.55),
                                     (60,4.,2.46,6.5),(64,4.,2.56,6.4)]):
            el=ET.SubElement(bar,'note') if i else ET.Element('note')
            if i==3:ET.SubElement(ET.SubElement(el,'notations'),'fermata')
            event=dict(midi=p,input_id=i,onset_s=t,offset_s=z)
            audio.append(event)
            proof.append(dict(event,supported=True,primary=True,second=True,second_onset=t+.002,second_end=z))
            notes.append(Obj(quarter=q,pitch=p,length=4. if i else .5,uid=i,event=event,element=el))
        self.data=dict(notes=proof)
        self.score=Obj(audio=audio,attacks=notes,bars=[None,Obj(node=bar,attacks=notes[1:],pitches=notes[1:],
                       start=4.,length=4.)],end=8.,positions={3.5:audio[:1],4.:audio[1:]})
        self.clock=Clock(np.arange(9.),.5*np.arange(9.),'adaptive',[])

    def test_delayed_sustained_final_chord(self):
        candidate=ending.final_pulse(self.score,self.clock,self.data)
        np.testing.assert_allclose(candidate.time([0.,1.,2.,3.,3.5,4.,8.]),[0.,.5,1.,1.5,1.8,2.4,6.4])
        self.assertEqual(candidate.pauses,[(4.,8.,2.)])
        self.assertAlmostEqual(self.clock.time(4.),2.)
        self.assertFalse(self.clock.pauses)

    def test_verified_group_keeps_both_attacks(self):
        group=self.score.bars[-1]
        group.divisions=24
        for n in self.score.attacks:
            n.bar,n.staff,n.voice=group,1,'1'
        for i,t in enumerate((2.40,2.42,2.44),1):
            self.score.audio[i]['onset_s']=t
            self.data['notes'][i].update(onset_s=t,second_onset=t+.002)
        clock=ending.final_pulse(self.score,self.clock,self.data)
        self.assertIsNotNone(clock)
        self.assertFalse(strikes.proposals(self.score,clock))
        offsets=strikes.proposals(self.score,clock,closing=True)
        self.assertEqual(offsets,{1:0.,2:.48,3:.96})

    def test_do_not_stretch_an_unverified_or_partial_hold(self):
        for change in [dict(supported=False),dict(second_end=4.),dict(second_onset=2.35)]:
            with patch.dict(self.data['notes'][1],change):
                self.assertIsNone(ending.final_pulse(self.score,self.clock,self.data))
        self.clock.method='midi'
        self.assertIsNone(ending.final_pulse(self.score,self.clock,self.data))
        self.clock.method='adaptive'
        self.score.audio.append(dict(input_id=4,midi=59,onset_s=3.7))
        self.assertIsNone(ending.final_pulse(self.score,self.clock,self.data))

    def test_partial_terminal_roll_does_not_change_other_releases(self):
        import mido
        group=self.score.bars[-1]
        group.divisions=24
        rows=[]
        for n in group.attacks:
            n.staff,n.bar=1,group
            n.element.set('id',strikes.PREFIX+str(n.uid))
            n.element.set('attack',str(n.uid))
            rows.append((1920,2,mido.Message('note_on',note=n.pitch,velocity=65)))
            rows.append((3840,1,mido.Message('note_off',note=n.pitch,velocity=0)))
        before=rows[:]
        missing=rows[:-1]
        self.assertFalse(ending.roll_only(self.score,[[],missing],480))
        self.assertEqual(missing,before[:-1])
        self.assertTrue(ending.roll_only(self.score,[[],rows],480))
        self.assertEqual(rows[1::2],before[1::2])
        self.assertEqual([r[0] for r in rows[::2]],[1940,1960,1980])


class Optical(unittest.TestCase):
    def test_io_binding_belongs_to_each_worker(self):
        class Model:
            encoder=Obj(encoder=Obj(io_binding=object),io_binding=None)
            decoder=Obj(net=Obj(io_binding=object),io_binding=None)
            def predict(self,_):
                return self.encoder.io_binding,self.decoder.io_binding
        base=Model()
        shared=reader._StaffInference(base)
        barrier=Barrier(2)
        def read(_):
            barrier.wait(timeout=5)
            a=shared.predict(None)
            self.assertEqual(a,shared.predict(None))
            return a
        with ThreadPoolExecutor(2)as pool:
            a,b=pool.map(read,range(2))
        self.assertIsNot(a[0],b[0])
        self.assertIsNot(a[1],b[1])
        self.assertIsNone(base.encoder.io_binding)
        self.assertIsNone(base.decoder.io_binding)

    def test_cancelled_prefetch_waits_before_cleanup(self):
        active,stop=Event(),Event()
        def prepare(source,scene,work,progress):
            active.set()
            for _ in range(2000):
                stop.wait(.001)
                progress('progress')
        with ThreadPoolExecutor(1) as pool,patch.object(workflow,'_read',side_effect=prepare):
            with workflow.prefetch(None,None,lambda _:None,pool.submit)as (work,future):
                self.assertTrue(active.wait(3))
                self.assertTrue(work.is_dir())
            self.assertFalse(work.exists())
            self.assertIsInstance(future.exception(),InterruptedError)

    def test_weak_hardware_preserves_serial_path(self):
        rows=[dict(space=9) for _ in range(5)]
        with patch('compute.cores',return_value=24),patch('compute.memory_tight',return_value=True):
            with reader._workers(rows,None)as pool:self.assertIsNone(pool)

    def test_no_thread_available_keeps_order_and_raw_data(self):
        with tempfile.TemporaryDirectory()as temp:
            rows=[]
            for i in range(3):
                file=Path(temp)/str(i)
                file.write_bytes(bytes([i]))
                rows.append(dict(file=file,staves=2,top=2,bottom=65,left=0,right=100,space=5))
            pool=Obj(submit=unittest.mock.Mock(side_effect=RuntimeError('no threads')))
            result=list(reader._ordered(rows,pool,None,None,{}))
            self.assertEqual([r[2] for r in result],[bytes([i]) for i in range(3)])
            self.assertTrue(all(r[3] is None for r in result))
            self.assertEqual(pool.submit.call_count,1)

    def _notes(self,durations,div=6):
        root=ET.fromstring('<score-partwise><part><measure number="1"><attributes>'
           f'<divisions>{div}</divisions><time><beats>3</beats><beat-type>4</beat-type>'
           '</time></attributes></measure></part></score-partwise>')
        m=root.find('part/measure')
        for ticks,kind,mark in durations:
            x=ET.fromstring('<note><pitch><step>C</step><octave>4</octave></pitch>'
                            f'<duration>{ticks}</duration><voice>1</voice><type>{kind}</type></note>')
            if mark is not None:
                mod=ET.SubElement(x,'time-modification')
                ET.SubElement(mod,'actual-notes').text='3'
                ET.SubElement(mod,'normal-notes').text='2'
                marks=ET.SubElement(x,'notations')
                for tag in mark.split():
                    ET.SubElement(marks,'tuplet',type=tag,number='1')
            ET.SubElement(x,'staff').text='1'
            m.append(x)
        return root

    def test_mixed_and_clipped_triplet_positions(self):
        for durations in ([(6,'quarter',None)]*2+[(2,'eighth','start stop'),(6,'quarter',None)],
                          [(6,'quarter',None),(4,'quarter','start'),(4,'quarter',''),(2,'eighth','stop')]):
            root=self._notes(durations)
            if sum(t for t,_,_ in durations)==16:
                # An independent staff proves that the last two ticks exist.
                m=root.find('part/measure')
                m.append(ET.fromstring('<backup><duration>16</duration></backup>'))
                m.append(ET.fromstring('<note><rest measure="yes"/><duration>18</duration>'
                                      '<voice>5</voice><staff>2</staff></note>'))
            expected=printing._events(printing.Notation(root))
            with tempfile.TemporaryDirectory()as tmp:
                path,events,_,changed=printing.prepare(root,Path(tmp))
                self.assertEqual(changed,[0])
                self.assertEqual(expected,events)
                actual=printing._events(printing.Notation(ET.parse(path).getroot()))
                # A temporary full-measure placeholder can extend the import
                # copy. The original pitches and all positions must be exact.
                self.assertEqual(actual[0][1],expected[0][1])

    def test_valid_short_triplet_has_no_projection(self):
        root=self._notes([(2,'32nd','start'),(2,'32nd',''),(2,'32nd','stop')],24)
        with tempfile.TemporaryDirectory()as tmp:
            self.assertIsNone(printing.prepare(root,Path(tmp)))

    def test_triplet_without_room_must_not_change_the_measure(self):
        root=self._notes([(6,'quarter',None),(4,'quarter','start'),
                          (4,'quarter',''),(2,'eighth','stop')])
        with tempfile.TemporaryDirectory()as tmp:
            with self.assertRaises(ValueError):
                printing.prepare(root,Path(tmp))
            self.assertFalse(list(Path(tmp).iterdir()))


if __name__=='__main__':unittest.main()
