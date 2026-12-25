"""Silent regressions for the actual player thread, without Qt or an audio driver."""
from pathlib import Path
import sys
from threading import Event
import time
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
from pianoplayer import NoteSequence,Player,Run,Timeline,play_frame
from playback_clock import ScheduledRun
from scoreedit import Notation


class SilentDevice:
    def __init__(self, *, blocked=False, fail=False):
        self.entered=Event()
        self.ready=Event()
        if not blocked:self.ready.set()
        self.fail=fail
        self.started=Event()
        self.released=Event()
        self.preview_stopped=Event()
        self.events=[]

    def connect(self):
        self.entered.set()
        if not self.ready.wait(4):raise TimeoutError('test device not released')
        if self.fail:raise OSError('earlier device failed')

    def press(self,ch,key,velocity):
        self.events.append(('press',ch,key))
        if ch==0:self.started.set()

    def lift(self,ch,key):
        self.events.append(('lift',ch,key))
        if ch==0:self.released.set()

    def pedal(self,ch,down):
        self.events.append(('pedal',ch,down))

    def silence(self,ch):
        self.events.append(('silence',ch))
        if ch==1:self.preview_stopped.set()

    def close(self):pass


class PlayerResilience(unittest.TestCase):
    def setUp(self):
        self.errors=[]
        self.line=NoteSequence([(0.,12.,60,80)],15.,pedals={0.:[True],14.:[False]})

    def player(self,*devices):
        pool=iter(devices)
        p=Player(self.errors.append,lambda:next(pool))
        self.addCleanup(p.close)
        for device in devices:self.addCleanup(device.ready.set)
        return p

    def test_native_retime_respects_integer_tick_boundaries(self):
        for when,already_played in ((.1454,True),(.1456,False)):
            with self.subTest(when=when):
                clock=SilentDevice()
                clock.now=0
                clock.tick=lambda:clock.now
                clock.clear=clock.events.clear
                line=NoteSequence([(when,.3054,60,80)],.45)
                scheduled=ScheduledRun(clock,Run(line,0.,1.))
                scheduled.fill(play_frame)
                clock.now=scheduled.first+145
                for rate in (1.6,.8,.25,2.):
                    scheduled.retime(rate)
                    scheduled.fill(play_frame)
                    keys=[e for e in clock.events if e[0]=='press']
                    self.assertEqual(len(keys),int(not already_played))
                    self.assertEqual([e[0] for e in clock.events].count('lift'),1)
                clock.now=scheduled._time(.3054)
                scheduled.retime(1.)
                scheduled.fill(play_frame)
                self.assertEqual(clock.events,[])

    def test_delayed_refill_does_not_dump_expired_attacks(self):
        clock=SilentDevice()
        clock.piano=clock
        clock.now=0
        clock.tick=lambda:clock.now
        clock.clear=clock.events.clear
        line=NoteSequence([(i*.06,i*.06+.045,60,80) for i in range(55)],4.)
        scheduled=ScheduledRun(clock,Run(line,0.,1.))
        scheduled.fill(play_frame)
        self.assertGreater(sum(e[0]=='press' for e in clock.events),25)
        clock.clear()
        clock.now=scheduled.first+3010
        scheduled.fill(play_frame)
        self.assertIn(('silence',0),clock.events)
        self.assertEqual(sum(e[0]=='press' for e in clock.events),5)

    def test_stopped_renderer_releases_worker_and_can_retry(self):
        clock=SilentDevice()
        clock.tick=lambda:100
        clock.clear=lambda:None
        device=SilentDevice()
        device.clock=clock
        fresh=SilentDevice()
        p=self.player(device,fresh)
        t=[0.]
        with patch('playback_clock.monotonic',lambda:t[0]):
            failed=p.play(self.line,0.)
            self.assertTrue(clock.started.wait(2))
            t[0]=2.
            deadline=time.perf_counter()+2.
            while not self.errors and time.perf_counter()<deadline:time.sleep(.005)
            self.assertIn('停止响应',failed.error)
            self.assertEqual(self.errors,[failed.error])
            p.play(self.line,0.)
            self.assertTrue(fresh.started.wait(2))

    def test_retime_keeps_clock_key_and_pedal(self):
        device=SilentDevice()
        clock=[100.]
        self.enterContext(patch('pianoplayer.monotonic',lambda:clock[0]))
        p=self.player(device)
        run=p.play(self.line,0.)
        self.assertTrue(device.started.wait(2))
        self.assertIn(('pedal',0,True),device.events)
        before=device.events.copy()
        expected=0.
        for rate in (1.5,2.,.5,1.):
            expected+=.25*run.speed
            clock[0]+=.25
            p.retime(run,rate)
            deadline=time.perf_counter()+2.
            while run.speed!=rate and time.perf_counter()<deadline:
                time.sleep(.001)
            self.assertEqual(run.speed,rate)
            self.assertIs(p.request,run)
            self.assertAlmostEqual(run.position(),expected)
        self.assertEqual(device.events,before)
        self.assertEqual(self.errors,[])

    def test_rounded_duration_reaches_last_note_off(self):
        # The last note's 15 ms minimum gives 0.13+0.015 > round(0.145,7).
        root=ET.fromstring("""<score-partwise><part><measure number="1">
          <attributes><divisions>100</divisions></attributes>
          <direction><sound tempo="60"/></direction>
          <note><rest/><duration>13</duration></note>
          <note><pitch><step>C</step><octave>4</octave></pitch><duration>1</duration></note>
        </measure></part></score-partwise>""")
        line=Timeline(Notation(root))
        self.assertEqual(line.frame_index(line.duration),len(line.frames)-1)
        self.assertFalse(line.frames[-1].active)
        device=SilentDevice()
        p=self.player(device)
        p.play(line,.13)
        self.assertTrue(device.started.wait(2))
        self.assertTrue(device.released.wait(2))
        self.assertEqual(self.errors,[])

    def test_replaced_start_does_not_report_stale_error(self):
        first=SilentDevice(blocked=True,fail=True)
        fresh=SilentDevice()
        p=self.player(first,fresh)
        p.play(self.line,0.)
        self.assertTrue(first.entered.wait(2))
        latest=p.play(self.line,.5)
        first.ready.set()
        self.assertTrue(fresh.started.wait(2))
        self.assertIs(p.request,latest)
        self.assertEqual(self.errors,[])

    def test_current_failure_is_still_reported_and_can_retry(self):
        fresh=SilentDevice()
        p=self.player(SilentDevice(fail=True),fresh)
        failed=p.play(self.line,0.)
        deadline=time.perf_counter()+2.
        while not self.errors and time.perf_counter()<deadline:
            time.sleep(.001)
        self.assertEqual(len(self.errors),1)
        self.assertIn('earlier device failed',self.errors[0])
        self.assertTrue(failed.error)
        p.play(self.line,0.)
        self.assertTrue(fresh.started.wait(2))
        self.assertEqual(len(self.errors),1)

    def test_stop_invalidates_in_flight_and_queued_previews(self):
        device=SilentDevice(blocked=True)
        p=self.player(device)
        p.preview([60])
        self.assertTrue(device.entered.wait(2))
        for _ in range(5):p.preview([60])
        p.preview_sequence(self.line)
        p.stop()
        device.ready.set()
        self.assertTrue(device.preview_stopped.wait(2))
        self.assertFalse(any(e[0]=='press' for e in device.events))
        p.play(self.line,0.)
        self.assertTrue(device.started.wait(2))
        self.assertEqual([e for e in device.events if e[0]=='press'],[('press',0,60)])
        self.assertEqual(self.errors,[])

    def test_invalid_speed_does_not_break_playback(self):
        device=SilentDevice()
        p=self.player(device)
        run=p.play(self.line,0.)
        self.assertTrue(device.started.wait(2))
        for rate in (0.,-1.,float('nan'),float('inf')):
            with self.subTest(rate=rate):
                with self.assertRaises(ValueError):p.play(self.line,0.,rate)
                with self.assertRaises(ValueError):p.retime(run,rate)
                self.assertIs(p.request,run)
                self.assertEqual(run.speed,1.)
        device.started.clear()
        p.play(self.line,.5)
        self.assertTrue(device.started.wait(2))
        self.assertEqual(self.errors,[])


if __name__=='__main__':
    unittest.main()
