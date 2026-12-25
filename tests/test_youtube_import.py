"""Offline YouTube import contracts. Synthetic URLs, no media or external tools."""
import os
import io
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import links
import sources


VIDEO_ID = 'TestId00001'
WATCH = 'https://www.youtube.com/watch?v=' + VIDEO_ID
SHORT = 'https://youtu.be/' + VIDEO_ID
ATTRIBUTION = 'https://www.youtube.com/attribution_link?u='


class YouTubeLinks(unittest.TestCase):
    def test_single_video_is_canonical(self):
        expected = links.Link('YouTube', VIDEO_ID, WATCH)
        for value in (
            WATCH + '&list=PLExample&index=3&t=90s',
            'music.youtube.com/watch?v=TestId00001',
            'https://m.youtube.com/watch?feature=share&amp;v=TestId00001',
            'www.youtube-nocookie.com/embed/TestId00001',
            'https://www.youtube.com/shorts/TestId00001?si=discard',
            'https://www.youtube.com/live/TestId00001',
            '分享「youtu.be/TestId00001」',
            '“https://youtu.be/TestId00001”',
            ATTRIBUTION + '%2Fwatch%3Fv%3DTestId00001',
        ):
            with self.subTest(value=value):
                self.assertEqual(links.parse(value), expected)

    def test_ambiguous_or_collection_links_are_rejected(self):
        for value in (
            SHORT + '?t=22,https://youtu.be/TestId00002',
            WATCH + '，https://youtu.be/TestId00002',
            WATCH + '&v=TestId00002',
            WATCH + '&v=',
            'https://www.youtube.com/playlist?list=PLExample',
            'https://www.youtube.com/watch?list=PLExample',
            'https://www.youtube.com/@example/live',
            'https://www.youtube.com/live',
            'https://www.youtube.com/feed/live',
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                links.parse(value)

    def test_host_and_attribution_boundaries(self):
        for value in (
            'https://youtube.com.example.invalid/watch?v=TestId00001',
            'https://www.youtube-nocookie.com.example.invalid/embed/TestId00001',
            'https://youtu.be@example.invalid/TestId00001',
            'https://youtu.be:42/TestId00001',
            ATTRIBUTION + 'https%3A%2F%2Fexample.invalid%2Fwatch%3Fv%3DTestId00001',
            ATTRIBUTION + '%2F%2Fexample.invalid%2Fwatch%3Fv%3DTestId00001',
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                links.parse(value)

    def test_download_command_selects_only_the_requested_video(self):
        link = links.parse(WATCH + '&list=PLExample&index=3')
        with patch.object(links, 'executable', side_effect=lambda name: Path(name + '.exe')):
            for audio_only in (False, True):
                args = links._command(link, audio_only=audio_only)
                self.assertEqual(args[-2:], ['--', WATCH])
                self.assertIn('--no-playlist', args)
                self.assertIn('--ignore-config', args)
                self.assertNotIn('--cookies-from-browser', args)
                self.assertNotIn('--cookies', args)
                self.assertNotIn('--no-check-certificates', args)


class YouTubeErrors(unittest.TestCase):
    def test_classification_prioritizes_the_actual_failure(self):
        cases = (
            ('ERROR: Requested format is not available. Use --list-formats', '格式|清晰度'),
            ('ERROR: Sign in to confirm you are not a bot', '登录|人机验证'),
            ('ERROR: HTTP Error 403: Forbidden', '403'),
            ('WARNING: Some formats may be unavailable\nERROR: HTTP Error 429: Too Many Requests', '429'),
            ('ERROR: [Errno 11001] getaddrinfo failed', 'DNS|域名|名称解析'),
            ('ERROR: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed', 'TLS|SSL|证书'),
        )
        for text, pattern in cases:
            with self.subTest(text=text):
                self.assertRegex(links._explain('YouTube', text), pattern)

    def test_messages_do_not_replay_private_diagnostics(self):
        detail = r'X:\FixtureOnly\input.tmp https://media.example.invalid/clip?tag=hiddenMarker'
        for reason in ('unknown failure', 'HTTP Error 403: Forbidden', 'getaddrinfo failed'):
            with self.subTest(reason=reason):
                message = links._explain('YouTube', f'ERROR: {reason} {detail}')
                self.assertTrue(message.strip())
                for private in ('FixtureOnly', 'input.tmp', 'https://', 'example.invalid', 'hiddenMarker'):
                    self.assertNotIn(private, message)


class YouTubeTransfers(unittest.TestCase):
    def simulate(self, error, *, audio=False):
        calls = []
        def process(args, cwd, **kwargs):
            calls.append(args)
            proc = MagicMock()
            proc.__enter__.return_value = proc
            if len(calls) == 1:
                proc.stdout = io.StringIO('ERROR: ' + error + '\n')
                proc.wait.return_value = 1
                (cwd / 'source.mkv').write_bytes(b'incomplete')
            else:
                self.assertFalse((cwd / 'source.mkv').exists())
                (cwd / 'source.mkv').write_bytes(b'complete')
                proc.stdout = io.StringIO('TITLE "Fixture"\nPROGRESS h264|aac|100%\n')
                proc.wait.return_value = 0
            return proc
        with TemporaryDirectory() as td, patch.object(links, 'executable', side_effect=str), \
                patch.object(links.subprocess, 'Popen', side_effect=process):
            try:
                path, title = links._fetch(links.parse(SHORT), Path(td), lambda _: None, audio_only=audio)
                result = path.read_bytes(), title
                self.assertEqual(list(Path(td).iterdir()), [path])
            except RuntimeError as exc:
                result = str(exc)
            return calls, result

    def test_format_fallback_is_isolated_and_bounded(self):
        for audio in (True, False):
            calls, result = self.simulate('Requested format is not available', audio=audio)
            self.assertEqual(result, (b'complete', 'Fixture'))
            self.assertEqual(len(calls), 2)
            self.assertEqual(calls[1][calls[1].index('-f') + 1], 'b[height<=1080]/b')
            for args in calls:
                self.assertEqual(args[-2:], ['--', WATCH])
                self.assertIn('--no-playlist', args)
                self.assertIn('--check-formats', args)
                self.assertNotIn('--cookies-from-browser', args)

    def test_no_fallback_after_access_errors(self):
        for reason in ('Sign in to confirm', 'HTTP Error 403: Forbidden',
                       'HTTP Error 429: Too Many Requests', 'DRM protected'):
            calls, error = self.simulate(reason + '\nERROR: Requested format is not available')
            self.assertEqual(len(calls), 1)
            self.assertIsInstance(error, str)
            self.assertNotIn('格式', error)


    def test_access_error_survives_long_format_logs(self):
        calls, error = self.simulate('HTTP Error 403: Forbidden\n' + 'Checking format\n' * 30 +
                                     'ERROR: Requested format is not available')
        self.assertEqual(len(calls), 1)
        self.assertIn('403', error)


class YouTubeSources(unittest.TestCase):
    def test_missing_audio_is_distinct_from_incomplete_verification(self):
        with patch.object(sources, 'executable', return_value='ffmpeg'), \
                patch.object(sources.subprocess, 'run') as run:
            run.return_value = MagicMock(returncode=1, stderr=b"Stream map '0:a:0' matches no streams.")
            self.assertEqual(sources.stream_hash('silent.mkv', audio=True), '')
            run.side_effect = sources.subprocess.TimeoutExpired('ffmpeg', 100)
            self.assertIsNone(sources.stream_hash('unknown.mkv', audio=True))
        picture = 'b' * 64
        for before, after in ((None, None), ('', None), (None, '')):
            with patch.object(sources, 'stream_hash', side_effect=[picture, after]):
                with self.assertRaisesRegex(ValueError, '未能核验'):
                    sources.verify_again('clip.mkv', dict(stream_sha256=picture, audio_sha256=before))

    def test_refetch_requires_matching_site_and_video(self):
        origin = dict(method='download', site='YouTube', id=VIDEO_ID, url=WATCH)
        self.assertTrue(sources.can_fetch({'origin': origin}))
        for change in ({'id': 'TestId00002'}, {'site': 'B站'}, {'method': 'local'},
                       {'url': 'https://example.invalid/watch?v=TestId00001'}):
            with self.subTest(change=change):
                self.assertFalse(sources.can_fetch({'origin': {**origin, **change}}))

    def test_same_picture_different_audio_is_rejected(self):
        # A remux can change the file hash without changing either stream.
        picture, original, changed = 'a' * 64, 'b' * 64, 'c' * 64
        legacy = dict(sha256='d' * 64, stream_sha256=picture)
        with patch.object(sources, 'fingerprint', return_value='e' * 64):
            for track in (original, ''):
                with self.subTest(silent=not track):
                    recorded = dict(legacy, audio_sha256=track)
                    with patch.object(sources, 'stream_hash',
                                      side_effect=lambda path, *, audio=False: track if audio else picture):
                        sources.verify_again(Path('remux.mkv'), recorded)
                    with patch.object(sources, 'stream_hash',
                                      side_effect=lambda path, *, audio=False: changed if audio else picture):
                        with self.assertRaises(ValueError):
                            sources.verify_again(Path('changed.mkv'), recorded)
                        sources.verify_again(Path('legacy.mkv'), legacy)

    def test_local_file_is_never_owned_by_the_download_job(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, SHIPU_JOB_TEMP=folder):
            source = Path(folder, 'local.mkv').resolve()
            source.write_bytes(b'fixture')
            with patch.object(sources, '_probe'), patch.object(sources, 'download') as fetch:
                with sources.temporary_video(SHORT, lambda _: None, local=source) as (path, meta):
                    self.assertEqual(path, source)
                    self.assertEqual(meta['method'], 'local')
                fetch.assert_not_called()
            with self.assertRaises(ValueError):
                with sources.temporary_video(SHORT, lambda _: None, fetch=lambda *a, **kw: (source, {})):
                    self.fail('A file outside the job directory must never be accepted')
            self.assertEqual(source.read_bytes(), b'fixture')


if __name__ == '__main__':
    unittest.main()
