"""Playback-only notation checks. No audio output and no score or MIDI export."""
import sys
from pathlib import Path
from threading import Event
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'app'))
from scoreedit import Notation
from pianoplayer import Player,Timeline


def token(name='E', octave=4, ticks=24, kind='quarter', *, chord=False, staff=1,
          voice=1, alteration=None, ties=(), marks=(), dynamic=100, dots=0):
    """Isolated key/engraving tokens for the parser, never a rendered score."""
    n=ET.Element('note',dynamics=str(dynamic))
    if chord:ET.SubElement(n,'chord')
    if name is None:ET.SubElement(n,'rest')
    else:
        pitch=ET.SubElement(n,'pitch')
        ET.SubElement(pitch,'step').text=name
        if alteration is not None:ET.SubElement(pitch,'alter').text=str(alteration)
        ET.SubElement(pitch,'octave').text=str(octave)
    ET.SubElement(n,'duration').text=str(ticks)
    ET.SubElement(n,'voice').text=str(voice)
    ET.SubElement(n,'staff').text=str(staff)
    ET.SubElement(n,'type').text=kind
    for _ in range(dots):ET.SubElement(n,'dot')
    for tie in ties:ET.SubElement(n,'tie',type=tie)
    if marks:
        group=ET.SubElement(ET.SubElement(n,'notations'),'ornaments')
        for m in marks:group.append(m)
    return n


def trem(strokes=3,kind='single'):
    n=ET.Element('tremolo',type=kind)
    n.text=str(strokes)
    return n


def trill(**options):
    return ET.Element('trill-mark',{k.replace('_','-'):str(v) for k,v in options.items()})


def wave(kind):
    return ET.Element('wavy-line',type=kind)


def track(*groups, fifths=0, bpm=120):
    root=ET.Element('score-partwise')
    part=ET.SubElement(root,'part')
    for i,notes in enumerate(groups):
        m=ET.SubElement(part,'measure',number=str(i+1))
        if not i:
            attrs=ET.SubElement(m,'attributes')
            ET.SubElement(attrs,'divisions').text='24'
            ET.SubElement(ET.SubElement(attrs,'key'),'fifths').text=str(fifths)
            ET.SubElement(m,'sound',tempo=str(bpm))
        for n in notes:m.append(n)
    score=Notation(root)
    original=ET.tostring(root)
    line=Timeline(score)
    assert ET.tostring(root)==original
    return line


def count(line):
    return sum(len(f.attacks) for f in line.frames)


class Signs(unittest.TestCase):
    def test_diatonic(self):
        for step,key,aux in [('E',0,65),('E',1,66),('B',0,72),('A',-1,70)]:
            line=track([token(step,marks=[trill(beats=5)])],fifths=key)
            notes=line.ornaments[0]
            self.assertEqual(len(notes),5)
            self.assertEqual([n[2] for n in notes],[line.pitches[0],aux]*2+[line.pitches[0]])
            self.assertEqual(notes[-1][1],line.duration)
            self.assertEqual(line.cue(.38),(0,))
            self.assertFalse(line.frames[-1].active)

    def test_accidental_and_reset(self):
        above=ET.Element('accidental-mark',placement='above')
        above.text='sharp'
        line=track([token('F',alteration=0),token(marks=[trill()])],
                   [token(marks=[trill()])],fifths=1)
        self.assertEqual(line.ornaments[1][1][2],65)
        self.assertEqual(line.ornaments[2][1][2],66)
        self.assertEqual(track([token(marks=[trill(),above])]).ornaments[0][1][2],66)
        line=track([token('F',alteration=0,staff=2),token(marks=[trill()])],fifths=1)
        self.assertEqual(line.ornaments[1][1][2],66)

    def test_written_playback_attributes(self):
        mark=trill(beats=6,trill_step='half',start_note='upper',two_note_turn='whole',
                   second_beat=15,last_beat=60)
        line=track([token('C',marks=[mark])])
        strokes=line.ornaments[0]
        self.assertEqual(len(strokes),8)
        self.assertEqual(strokes[0][2],61)
        self.assertEqual(strokes[-2][2:],(58,83))
        self.assertEqual(strokes[-1][2:],(60,90))
        self.assertAlmostEqual(strokes[1][0],.075)
        self.assertAlmostEqual(strokes[5][0],.30)
        below=track([token('C',marks=[trill(beats=4,start_note='below')])])
        self.assertEqual(below.ornaments[0][0][2],59)
        quick=track([token(marks=[trill(beats=6,accelerate='yes')])]).ornaments[0]
        self.assertGreater(quick[1][0]-quick[0][0],quick[-1][0]-quick[-2][0])

    def test_single_symbol_and_wave_are_one_gesture(self):
        line=track([token(marks=[trill(beats=5),wave('start'),wave('stop')])])
        self.assertEqual(count(line),5)
        line=track([token(marks=[trill(beats=5),wave('start')])],[token(marks=[wave('stop')])],
                   [token()])
        self.assertEqual(count(line),11)
        self.assertEqual(set(line.ornaments),{0,1})
        loose=track([token(marks=[wave('start')])],[token()])
        self.assertEqual(set(loose.ornaments),{0})

    def test_no_duplicate_of_written_roll_or_wave_leaking_past_rest(self):
        notes=[token('EF'[i%2],ticks=3,kind='32nd',
                     marks=([trill(),wave('start')] if i==0 else [wave('stop')] if i==7 else []))
               for i in range(8)]
        line=track(notes)
        self.assertFalse(line.ornaments)
        self.assertEqual(count(line),8)
        line=track([token(marks=[wave('start')]),token(None,marks=[wave('stop')]),token()])
        self.assertEqual(set(line.ornaments),{0})

    def test_ties_no_duplicate_attacks(self):
        line=track([token(marks=[trill(beats=9),wave('start')],ties=['start'])],
                   [token(marks=[wave('stop')],ties=['stop'])])
        self.assertEqual(count(line),9)
        self.assertEqual(line.ornaments[0][-1][1],1.)
        self.assertEqual(line.cue(.55),(1,))
        self.assertEqual(line.bars,[0.,.5])

    def test_same_key_slashes(self):
        for kind,ticks,slashes,expected in [('quarter',24,3,8),('quarter',24,2,4),
                                             ('half',48,3,16),('eighth',12,1,2),('whole',96,3,32)]:
            line=track([token(kind=kind,ticks=ticks,marks=[trem(slashes)])])
            self.assertEqual(count(line),expected)
            rows=line.ornaments[0]
            self.assertTrue(all(y[0]>x[1] and x[1]>x[0] for x,y in zip(rows,rows[1:])))
            self.assertTrue(all(r[2:]==(64,90) for r in rows))
        self.assertEqual(count(track([token(marks=[trem(2)],dots=1,ticks=36)])),6)
        self.assertGreater(count(track([token(marks=[trem(0,'unmeasured')])])),2)

    def test_tied_tremolo_and_tempo(self):
        line=track([token(marks=[trem(2)],ties=['start'])],
                   [ET.Element('sound',tempo='60'),token(ties=['stop'])])
        rows=line.ornaments[0]
        self.assertEqual(count(line),8)
        self.assertEqual(rows[4][0],.5)
        self.assertAlmostEqual(rows[1][0],.125)
        self.assertAlmostEqual(rows[5][0]-rows[4][0],.25)
        self.assertEqual(rows[-1][1],1.5)

    def test_pair_and_unrelated_held_note(self):
        back=ET.Element('backup')
        ET.SubElement(back,'duration').text='48'
        line=track([token(marks=[trem(2,'start')]),token('G',marks=[trem(2,'stop')],dynamic=70),
                    back,token('C',octave=3,kind='half',ticks=48,voice=5,staff=2)])
        self.assertEqual(count(line),9)
        self.assertEqual(len(line.ornaments[0]),4)
        self.assertEqual(len(line.ornaments[1]),4)
        self.assertEqual(line.ornaments[1][0][3],63)
        self.assertTrue(all(48 in frame.active for frame in line.frames[:-1]))
        for t in (.0,.125,.25,.5,.875):
            self.assertEqual(line.frames[line.frame_index(t)].active.get(48),90)
        self.assertEqual(count(line.ornament_preview(0,.5,False,True)),4)
        self.assertEqual(count(line.ornament_preview(1,.5,False,True)),4)

    def test_chord_preview(self):
        line=track([token(marks=[trill(beats=5)]),token('G',chord=True)])
        self.assertEqual(count(line),6)
        self.assertTrue(all(67 in f.active for f in line.frames[:-1]))
        self.assertEqual(count(line.ornament_preview(0,.35,False,True)),4)
        self.assertEqual(count(line.ornament_preview(1,.35,True,True)),5)
        self.assertIsNone(line.ornament_preview(1,.35,False,True))
        fixed=line.ornament_preview(0,.35,True,False)
        self.assertTrue(all(v==82 for f in fixed.frames for v in f.active.values()))

    def test_tremolo_chord_only_once(self):
        line=track([token(marks=[trem(2)]),token('G',chord=True,marks=[trem(2)])])
        self.assertEqual(count(line),8)
        self.assertEqual(len(line.ornaments),2)
        self.assertEqual(count(line.ornament_preview(1,.5,True,True)),8)
        self.assertEqual(count(line.ornament_preview(1,.5,False,True)),4)

    def test_bad_or_missing_markers(self):
        for m in (trem(3,'start'),trem(2,'stop'),trem(-1),trem(15),trem('bad'),wave('stop')):
            line=track([token(marks=[m])])
            self.assertEqual(count(line),1)
            self.assertFalse(line.ornaments)
        self.assertEqual(count(track([token(ticks=1,marks=[trill()])])),1)
        self.assertEqual(count(track([token('G',9,marks=[trill()])])),1)
        self.assertLess(count(track([token(marks=[trill(beats=1e50)])])),30)
        self.assertEqual(count(track([token(marks=[trem(3,'start')]),token(None),
                                      token('F',marks=[trem(3,'stop')])])),2)


class WrittenAttacks(unittest.TestCase):
    @staticmethod
    def repeated_pair(*,stacked=(4,),measured=None):
        notes=[token('EF'[i%2],ticks=3,kind='32nd',chord=i in stacked) for i in range(8)]
        with patch('rapid._reference',return_value=measured or {}):
            return track(notes)

    def test_measured_stack_and_cursor(self):
        line=self.repeated_pair(measured={i:i*.055 for i in range(8)})
        self.assertEqual(line.starts[3],line.starts[4])
        times=[line.sounding_start(i) for i in range(8)]
        self.assertTrue(all(a<b for a,b in zip(times,times[1:])))
        self.assertEqual((times[0],times[-1]),(line.starts[0],line.starts[7]))
        self.assertEqual(count(line),8)
        for uid,t in enumerate(times):
            self.assertEqual(line.cue(t),(uid,))
            self.assertEqual(line.frames[line.frame_index(t)].attacks,{line.pitches[uid]})

    def test_unverified_chord_and_rolled_dyads(self):
        for ref in ({}, {i:i*.055 for i in range(7)}, {i:0. for i in range(8)},
                    {i:i*.17 for i in range(8)}, {i:i*.055 for i in range(8) if i!=1}):
            line=self.repeated_pair(measured=ref)
            self.assertEqual(line.sounding_start(3),line.sounding_start(4))
            self.assertEqual(count(line),8)
        line=self.repeated_pair(stacked=(1,3,5,7),measured={i:i*.027 for i in range(8)})
        self.assertFalse(line.rapid)
        self.assertEqual(count(line),8)

    def test_repeated_key_has_short_releases_without_added_hits(self):
        line=track([token(ticks=3,kind='32nd') for _ in range(8)])
        self.assertEqual(count(line),8)
        for uid in range(7):
            self.assertLess(line.rapid[uid][1],line.starts[uid+1])
            self.assertEqual(line.sounding_start(uid),line.starts[uid])
        self.assertFalse(track([token() for _ in range(8)]).rapid)
        self.assertFalse(track([token('EF'[i%2] if i!=4 else None,ticks=3,kind='32nd')
                                for i in range(9)]).rapid)

    def test_review_replaces_only_marked_bars(self):
        from ui.musicreview import _gesture_bars
        line=track([token()],[token(marks=[trill(beats=7)])],[token()])
        bars=[{'bar':n} for n in line.numbers]
        result=_gesture_bars(line,bars)
        self.assertEqual(set(result),{1})
        self.assertEqual(len(result[1]),7)
        self.assertEqual(result[1][0][0],0.)
        self.assertFalse(_gesture_bars(line,bars[::-1]))


class Device:
    """A silent event recorder with the same two-channel interface as Piano."""
    def __init__(self):
        self.keys=[set(),set()]
        self.attacks=[]
        self.changed=Event()
        self.closed=False

    def connect(self):pass

    def press(self,ch,key,v):
        assert key not in self.keys[ch]
        self.keys[ch].add(key)
        self.attacks.append((ch,key,v,time.perf_counter()))
        self.changed.set()

    def lift(self,ch,key):
        self.keys[ch].remove(key)
        self.changed.set()

    def silence(self,ch):
        self.keys[ch].clear()
        self.changed.set()

    def close(self):self.closed=True


class Scheduling(unittest.TestCase):
    def setUp(self):
        self.device=Device()
        self.errors=[]
        self.player=Player(self.errors.append,lambda:self.device)

    def tearDown(self):
        self.player.close()
        self.assertFalse(self.errors,self.errors)

    def wait(self,done):
        deadline=time.monotonic()+4
        while not done():
            self.assertLess(time.monotonic(),deadline,self.errors)
            self.device.changed.wait(.025)
            self.device.changed.clear()

    def test_seek_speed_and_release(self):
        line=track([token(marks=[trill(beats=8)])])
        for start,rate in [(0.,1.),(.13,2.),(.32,.5)]:
            self.device.attacks.clear()
            run=self.player.play(line,start,rate)
            wanted=[r[2] for r in line.ornaments[0] if r[1]>start]
            self.wait(lambda: run.origin is not None and run.position()>=line.duration
                      and len(self.device.attacks)>=len(wanted) and not self.device.keys[0])
            self.assertEqual([r[1] for r in self.device.attacks],wanted)
            self.assertFalse(self.device.keys[1])

    def test_preview_then_normal_key(self):
        line=track([token(marks=[trem()])])
        self.player.preview_sequence(line.ornament_preview(0,.41,False,True))
        self.wait(lambda:len(self.device.attacks)>=2)
        self.player.preview([55],.19)
        self.wait(lambda:any(r[1]==55 for r in self.device.attacks))
        self.wait(lambda:not self.device.keys[1])
        self.assertEqual(self.device.attacks[-1][:3],(1,55,82))
        self.assertFalse(self.device.keys[0])

    def test_preview_off_and_pause(self):
        line=track([token(marks=[trill(beats=6)])])
        self.player.preview_sequence(line.ornament_preview(0,.5,False,True))
        self.wait(lambda:len(self.device.attacks)>=1)
        self.player.release()
        self.wait(lambda:not self.device.keys[1])
        self.player.play(line,0.)
        self.wait(lambda:self.device.keys[0])
        self.player.pause()
        self.wait(lambda:not any(self.device.keys))
        n=len(self.device.attacks)
        time.sleep(.10)
        self.assertEqual(len(self.device.attacks),n)


if __name__=='__main__':
    unittest.main()
