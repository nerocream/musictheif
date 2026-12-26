"""Exercise the desktop-to-worker handoff without loading models or media."""
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import worker


class WorkerOptions(unittest.TestCase):
    def dispatch(self, options):
        calls = []

        # Keep strict signatures: a blanket filter for unknown keys would
        # silently drop user settings when the two sides go out of sync.
        def process(src, *, emit, base, compare, feedback):
            calls.append(('run', src, base, compare, feedback))
            return 'score'

        def retry(previous, *, emit, base, compare):
            calls.append(('retry', previous, base, compare))
            return 'revision'

        pipeline = SimpleNamespace(process=process, retry_vision=retry)
        line = json.dumps(options, ensure_ascii=False) + '\n'
        stdin = SimpleNamespace(buffer=io.BytesIO(line.encode('utf8')))
        with patch.dict(sys.modules, pipeline=pipeline), patch.object(sys, 'stdin', stdin), \
                patch.object(worker, 'own_children'), patch.object(worker, 'send') as send:
            worker.main()
        return calls, send.call_args_list

    def test_old_window_retries_a_normal_mp3_like_a_new_window(self):
        current = dict(src='练习 (-Piano version-).mp3', base='scores', compare=True, feedback=False)
        normal = self.dispatch(current)
        self.assertEqual(normal[0], [('run', current['src'], 'scores', True, False)])
        self.assertEqual(normal[1], [(('done', 'score'), {})])
        for value in ('mp3', 'wav', None):
            self.assertEqual(self.dispatch(dict(current, audio_format=value)), normal)

    def test_retry_vision_keeps_its_own_options(self):
        calls, messages = self.dispatch(dict(action='retry', src='previous', base='scores',
                                             compare=False, audio_format='mp3'))
        self.assertEqual(calls, [('retry', 'previous', 'scores', False)])
        self.assertEqual(messages, [(('done', 'revision'), {})])

    def test_unrelated_unknown_options_are_still_errors(self):
        with self.assertRaisesRegex(TypeError, 'unknown_setting'):
            self.dispatch(dict(src='test.mp3', base='scores', compare=True, feedback=True,
                               audio_format='mp3', unknown_setting=True))

    def test_unknown_action_is_not_run(self):
        with self.assertRaisesRegex(ValueError, '未知任务'):
            self.dispatch(dict(src='test.mp3', action='other', audio_format='mp3'))


if __name__ == '__main__':
    unittest.main()
