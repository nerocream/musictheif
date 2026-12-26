"""Regression checks for grace timing using isolated key presses, no audio device."""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
import xml.etree.ElementTree as ET

import mido

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'app'))
from pianoplayer import Run,Timeline,play_frame
from scoreedit import Notation


def key(*,grace=False,chord=False,staff=1,pitch='C',timing='',tie=''):
    mark = '<grace slash="yes"/>' if grace else ''
    duration = '' if grace else '<duration>24</duration>'
    return (f'<note {timing}>{mark}'+('<chord/>' if chord else '')+
            f'<pitch><step>{pitch}</step><octave>4</octave></pitch>{duration}{tie}'
            f'<voice>{staff}</voice><staff>{staff}</staff></note>')


REST = '<note><rest/><duration>24</duration></note>'
BACK = '<backup><duration>24</duration></backup>'
G = key(grace=True)


def score(*bars):
    part = ''.join(f'<measure number="{i}">{body}</measure>' for i,body in enumerate(bars))
    return ('<score-partwise><part>'+part.replace('<measure number="0">',
            '<measure number="0"><attributes><divisions>24</divisions></attributes>'
            '<sound tempo="120"/>',1)+'</part></score-partwise>').encode()


def line(*bars,rows=None):
    doc = Notation(ET.fromstring(score(*bars)))
    before = ET.tostring(doc.root)
    result = Timeline(doc,articulation=rows)
    assert before==ET.tostring(doc.root)
    return result


def attacks(track,k=60):
    return [t for t,f in zip(track.times,track.frames) if k in f.attacks]


def events():
    rows = [dict(input_id=i,midi=60,velocity=63+i,onset_s=t,key_up_s=t+.046)
            for i,t in enumerate((.71,.82,.93,1.05))]
    rows[-1].update(xml_index=4,written_start_s=.75)
    return rows


class GracePlayback(unittest.TestCase):
    def test_measured_repetitions_use_performed_spacing_not_a_single_frame(self):
        track = line(REST,G*3+key()+BACK+key(staff=2,pitch='E'),rows=events())
        self.assertEqual(attacks(track),[.46,.57,.68,.8])
        self.assertEqual(attacks(track,64),[.5])
        self.assertEqual([track.starts[i] for i in range(1,5)],[.5]*4)
        self.assertEqual([track.sounding_start(i) for i in range(1,5)],attacks(track))
        self.assertEqual(track.duration,1.)
        self.assertEqual(track.bar_entry(1),.46)
        self.assertEqual(track.bar_at(.46),0)
        self.assertEqual(track.location(.46),(1,1))
        self.assertEqual(track.cursor_bar(.45),0)
        self.assertEqual(track.cue(.68),(3,))
        self.assertEqual(track.velocities[2],64)
        self.assertEqual(track.chords[3],{60:65})
        self.assertEqual(track.graces[1][1],.506)
        device = Mock()
        held,pedal = set(),False
        for frame in track.frames:
            held,pedal = play_frame(device,held,pedal,frame)
        self.assertFalse(held)
        self.assertEqual([name for name,args,_ in device.mock_calls if args[1]==60],
                         ['press','lift']*4)
        from ui.musicreview import _gesture_bars,_notes
        clips = _gesture_bars(track,[{'bar':'0'},{'bar':'1'}])
        self.assertFalse(clips[0])
        self.assertEqual(sorted(round(t,3) for t,_,k,_ in clips[1] if k==60),[0.,.11,.22,.34])
        plan = dict(bars=[{'bar':'0','start_s':.25},{'bar':'1','start_s':.75}])
        rows = events()
        rows[-1]['bar'] = '1'
        for r in rows:
            r['pedal_end_s'] = r['key_up_s']
        excerpt = _notes(plan,rows,1,True,grace_bars=track.grace_bars)
        self.assertEqual([round(t,3) for t,_,_,_ in excerpt],[0.,.11,.22,.34])
        self.assertFalse(_notes(plan,rows,0,True,grace_bars=track.grace_bars))

    def test_jump_starts_on_the_grace_without_restriking_the_previous_bar(self):
        track = line(key(pitch='E')+key(pitch='G',chord=True,tie='<tie type="start"/>'),
                     G+key()+key(pitch='G',chord=True,tie='<tie type="stop"/>'))
        start = track.bar_entry(1)
        first = track.frame_index(start)
        normal = Run(track,0.,1.)
        jump = Run(track,start,1.)
        self.assertEqual(set(normal.frame(first).active),{60,64,67})
        self.assertEqual(set(jump.frame(first).active),{60,67})
        self.assertEqual(normal.frame(first).attacks,jump.frame(first).attacks)
        self.assertIs(jump.frame(first+1),normal.frame(first+1))
        self.assertIs(Run(track,start+.01,1.).frame(first),normal.frame(first))

    def test_fallback_at_start_keeps_chords_and_other_staff_on_their_own_clock(self):
        group = G+key(grace=True,chord=True,pitch='E')
        track = line(group*2+key()+key(chord=True,pitch='E')+BACK+key(staff=2,pitch='G'))
        self.assertEqual(len(attacks(track)),3)
        self.assertEqual(attacks(track),attacks(track,64))
        self.assertEqual(attacks(track,67),[0.])
        self.assertEqual(track.duration,.5)
        self.assertEqual(track.bar_entry(0),0.)
        self.assertGreater(track.sounding_start(4),track.sounding_start(2))
        self.assertLess(track.sounding_start(4),.25)

    def test_unverified_series_and_malformed_data_stay_ordered(self):
        reference = line(REST,G*3+key())
        self.assertEqual(len(attacks(reference)),4)
        self.assertEqual(attacks(reference)[-1],.5)
        for change in (dict(midi=63),dict(onset_s=-1),dict(key_up_s=float('nan')),
                       dict(key_up_s=None),dict(onset_s=.71)):
            rows = events()
            rows[1].update(change)
            self.assertEqual(attacks(line(REST,G*3+key(),rows=rows)),attacks(reference))

    def test_existing_calibration_beats_default_and_grace_does_not_split_tie(self):
        fixed = key(grace=True,timing='attack="-4.8" release="-2.4"')
        track = line(REST,fixed+key(tie='<tie type="start"/>'),key(tie='<tie type="stop"/>'))
        self.assertEqual(track.graces[1][:2],(.4,.45))
        self.assertEqual(attacks(track),[.4,.5])
        self.assertEqual(track.duration,1.5)
        self.assertEqual(track.frames[-1].active,{})

    def test_a_held_predecessor_releases_before_repeating(self):
        rows = events()
        rows[0].update(onset_s=.61,key_up_s=.66)
        rows[-1].update(xml_index=2,onset_s=.75)
        track = line(key(),G+key(),rows=[rows[0],rows[-1]])
        self.assertEqual(attacks(track),[0.,.36,.5])
        self.assertNotIn(60,track.frames[track.frame_index(.45)].active)

    def test_notation_and_midi_must_still_match_the_edition(self):
        with TemporaryDirectory() as stage:
            root = Path(stage)
            xml,midi = root/'score.musicxml',root/'performance.mid'
            xml.write_bytes(score(REST,G*3+key()))
            rows = events()
            mid = mido.MidiFile(ticks_per_beat=500)
            tr = mid.add_track()
            tick = 0
            for row in rows:
                on = round(row['onset_s']*1000)
                tr.append(mido.Message('note_on',note=60,velocity=row['velocity'],time=on-tick))
                tr.append(mido.Message('note_off',note=60,time=46))
                tick = on+46
            mid.save(midi)
            def digest(p):
                return hashlib.sha256(p.read_bytes()).hexdigest()
            a = root/'analysis'
            a.mkdir()
            data = dict(xml_sha256=digest(xml),midi_sha256=digest(midi))
            (a/'musical.json').write_text(json.dumps(data),'utf8')
            (a/'articulation.json').write_text(json.dumps(rows),'utf8')
            expected = [.46,.57,.68,.8]
            self.assertEqual(attacks(Timeline.printed(xml)),expected)
            variant = root/'feedback'
            variant.mkdir()
            edited = variant/xml.name
            edited.write_bytes(score(REST+BACK+REST,G*3+key()))
            report = dict(status='improved',base_xml=digest(xml),sha256=digest(edited),
                          note_ids=[-1,0,1,2,3,4])
            (variant/'result.json').write_text(json.dumps(report),'utf8')
            self.assertEqual(attacks(Timeline.printed(edited)),expected)
            fallback = attacks(line(REST,G*3+key()))
            doc = Notation(ET.parse(xml).getroot())
            doc.state = {'measures':{'1':'changed'}}
            self.assertEqual(attacks(Timeline(doc,xml)),fallback)
            edited.write_bytes(edited.read_bytes()+b' ')
            self.assertEqual(attacks(Timeline.printed(edited)),fallback)
            midi.write_bytes(b'replaced')
            self.assertEqual(attacks(Timeline.printed(xml)),fallback)


if __name__=='__main__':
    unittest.main()
