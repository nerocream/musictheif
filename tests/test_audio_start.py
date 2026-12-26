"""No hardware, network, scores or speakers needed for playback fault injection."""
from pathlib import Path
import sys
from threading import Event
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from pianoplayer import NoteSequence, Piano, Player, Run, play_frame
from playback_clock import ScheduledRun


class Stream:
    """An audio clock whose sample progress is controlled by the test."""
    def __init__(self, *, voices=True):
        self.piano = self.clock = self
        self.driver = True
        self.ms = 0
        self.voices = voices
        self.opened = Event()
        self.attacked = Event()
        self.closed = Event()
        self.reconnect = Mock()
        self.route_changed = Mock(return_value=False)
        self.notes = []

    def tick(self):
        return self.ms

    def connect(self):
        self.opened.set()

    def close(self):
        self.closed.set()

    def press(self, channel, key, velocity):
        self.notes.append((self.at, key, velocity))
        self.attacked.set()

    def sounding(self):
        return self.voices

    def silence(self, channel): pass
    def lift(self, *args): pass
    def clear(self): pass


def until(test):
    end = time.perf_counter() + 3
    while not test():
        if time.perf_counter() > end:
            raise AssertionError('timed out waiting for audio worker')
        time.sleep(.003)


class AudioStart(unittest.TestCase):
    def setUp(self):
        self.line = NoteSequence([(0., .48, 60, 1)], .5)
        self.errors = []
        self.now = 0.

    def player(self, *devices):
        pool = iter(devices)
        player = Player(self.errors.append, lambda: next(pool))
        self.addCleanup(player.close)
        return player

    def test_prepared_handle_not_enough_and_failed_driver_is_dropped(self):
        piano = object.__new__(Piano)
        piano.driver = 1
        piano.synth, piano.settings = 10, 20
        piano.clock = Stream()
        piano.endpoint, piano.checked_at = 'old', -1.
        piano.lib = Mock()
        piano.lib.fluid_settings_setstr.return_value = 0
        piano.lib.new_fluid_audio_driver.side_effect = [2, 3]
        with patch('audio_output.default_output', return_value='new'), \
                patch.object(piano, '_ready', side_effect=[False, True]):
            piano.connect()
        self.assertEqual(piano.driver, 3)
        self.assertEqual(piano.endpoint, 'new')
        self.assertEqual([c.args for c in piano.lib.delete_fluid_audio_driver.call_args_list],
                         [(1,), (2,)])
        self.assertEqual([c.args[-1] for c in piano.lib.fluid_settings_setstr.call_args_list],
                         [b'wasapi', b'dsound'])

    def test_same_default_stale_warm_stream_and_all_backends_fail(self):
        piano = object.__new__(Piano)
        piano.driver, piano.synth, piano.settings = 1, 10, 20
        piano.clock = Stream()
        piano.endpoint, piano.checked_at = 'same', -1.
        piano.lib = Mock()
        piano.lib.fluid_settings_setstr.return_value = 0
        piano.lib.new_fluid_audio_driver.side_effect = [2, 3, 4]
        def step(delay):
            self.now += delay
        with patch('audio_output.default_output', return_value='same'), \
                patch('pianoplayer.monotonic', lambda: self.now), patch('pianoplayer.sleep', step):
            with self.assertRaisesRegex(OSError, '播放设备'):
                piano.connect()
        self.assertFalse(piano.driver)
        self.assertEqual(piano.lib.delete_fluid_audio_driver.call_count, 4)
        self.assertLess(self.now, 1.5)

    def test_frozen_stream_never_finishes_short_score_or_retriggers_notes(self):
        stream = Stream()
        run = Run(self.line, 0., 1., 0.)
        with patch('playback_clock.monotonic', lambda: self.now), \
                patch('pianoplayer.monotonic', lambda: self.now):
            schedule = ScheduledRun(stream, run)
            schedule.fill(play_frame)
            self.now = .52
            self.assertEqual(run.position(), 0.)
            self.now = .62
            schedule.fill(play_frame)
            stream.reconnect.assert_called_once()
            self.assertEqual(run.position(), 0.)
            stream.ms = schedule.first + 180
            schedule.fill(play_frame)
            self.now += .28
            self.assertAlmostEqual(run.position(), .18)
            stream.ms = schedule.end
            self.assertEqual(schedule.fill(play_frame), 0.)
            self.assertEqual(run.position(), self.line.duration)
            self.assertEqual(stream.notes, [(15, 60, 1)])

    def test_second_immediate_stall_is_reported_once_without_spinning(self):
        stream = Stream()
        with patch('playback_clock.monotonic', lambda: self.now):
            schedule = ScheduledRun(stream, Run(self.line, .08, 2.))
            schedule.fill(play_frame)
            self.now = .6
            schedule.fill(play_frame)
            self.now = 1.2
            with self.assertRaisesRegex(OSError, '停止响应'):
                schedule.fill(play_frame)
        stream.reconnect.assert_called_once()

    def test_new_route_reopens_once_without_restarting_the_score(self):
        stream = Stream()
        stream.route_changed.side_effect = [True, False]
        run = Run(NoteSequence([(0., 4., 62, 70)], 5.), .4, 1.25)
        with patch('playback_clock.monotonic', lambda: self.now):
            schedule = ScheduledRun(stream, run)
            schedule.fill(play_frame)
            for i in range(1, 22):
                self.now = i / 10
                stream.ms = i * 100
                schedule.fill(play_frame)
            stream.reconnect.assert_called_once()
            self.assertEqual(len(stream.notes), 1)
            self.assertEqual(run.speed, 1.25)
            self.assertAlmostEqual(run.position(), .4 + (2.1 - .015 - .04) * 1.25, delta=.005)

    def test_rests_and_short_staccato_are_not_failures(self):
        stream = Stream(voices=False)
        line = NoteSequence([(2., 2.008, 60, 1)], 4.)
        run = Run(line, 0., 1.)
        schedule = ScheduledRun(stream, run)
        for stream.ms in range(0, 4100, 40):
            schedule.fill(play_frame)
        self.assertEqual(run.position(), 4.)
        stream.reconnect.assert_not_called()

    def test_silent_synth_rebuilds_once_at_first_real_note(self):
        empty, healthy = Stream(voices=False), Stream()
        player = self.player(empty, healthy)
        player.prepare()
        self.assertTrue(empty.opened.wait(2))
        run = player.play(NoteSequence([(.2, .8, 60, 1)], 1.), 0., 1.25)
        self.assertTrue(empty.attacked.wait(2))
        for t in (210, 250, 290):
            empty.ms = t
            until(lambda: run.position() > (t - 20) * .00125 or empty.closed.is_set())
        self.assertTrue(healthy.attacked.wait(2))
        self.assertTrue(empty.closed.is_set())
        self.assertIs(player.request, run)
        self.assertEqual(run.offset, .2)
        self.assertEqual(run.speed, 1.25)
        self.assertEqual(healthy.notes, [(15, 60, 1)])
        healthy.ms = 700
        until(lambda: run.position() == 1.)
        self.assertFalse(self.errors)

    def test_confirmed_empty_output_is_bounded_and_a_fresh_play_still_works(self):
        first, second, third = Stream(voices=False), Stream(voices=False), Stream()
        p = self.player(first, second, third)
        run = p.play(self.line, 0.)
        for device in (first, second):
            self.assertTrue(device.attacked.wait(2))
            for t in (50, 90, 130):
                device.ms = t
                until(lambda: run.position() > (t - 20) / 1000 or device.closed.is_set())
        until(lambda: self.errors)
        self.assertIn('未能发声', run.error)
        self.assertEqual(self.errors, [run.error])
        self.assertFalse(third.opened.is_set())
        p.play(self.line, .1)
        self.assertTrue(third.attacked.wait(2))

    def test_mute_warning_checks_level_without_changing_it(self):
        import audio_output
        def read_mixer(mute, level):
            def method(obj, slot, *types):
                self.assertIn(slot, (6, 4))
                def get(interface, value):
                    value._obj.value = mute if slot == 6 else level
                    return 0
                return get
            with patch.object(audio_output, '_method', side_effect=method):
                return audio_output._muted(object(), 6, 4)
        self.assertTrue(read_mixer(1, .9))
        self.assertTrue(read_mixer(0, 0.))
        self.assertFalse(read_mixer(0, .001))

    def test_failed_prewarm_is_closed_and_explicit_start_gets_fresh_device(self):
        warm, fresh = Stream(), Stream()
        warm.connect = Mock(side_effect=OSError('unavailable'))
        player = self.player(warm, fresh)
        player.prepare()
        self.assertTrue(warm.closed.wait(2))
        self.assertFalse(self.errors)
        player.play(self.line, 0.)
        self.assertTrue(fresh.attacked.wait(2))
        self.assertFalse(self.errors)

    def test_stop_while_reopening_cancels_stale_play(self):
        first = Stream()
        block, entered = Event(), Event()
        def reconnect():
            entered.set()
            block.wait(2)
        first.reconnect.side_effect = reconnect
        p = self.player(first)
        self.addCleanup(block.set)
        with patch('playback_clock.monotonic', lambda: self.now):
            run = p.play(self.line, 0.)
            self.assertTrue(first.attacked.wait(2))
            self.now = 1.
            self.assertTrue(entered.wait(2))
            p.stop()
            block.set()
            p.close()
            self.assertEqual(run.position(), 0.)
            self.assertEqual(len(first.notes), 1)
            self.assertFalse(self.errors)


if __name__ == '__main__':
    unittest.main()
