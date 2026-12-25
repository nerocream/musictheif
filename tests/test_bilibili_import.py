"""Offline contracts for Bilibili-only import. No remote requests or real video URLs."""
from io import StringIO
from pathlib import Path
import os
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
import links
import sources


VIDEO_ID = 'BV1Test00001-P2'
WATCH = 'https://www.bilibili.com/video/BV1Test00001/?p=2'
SHORT = 'https://b23.tv/TestShort'


def redirect(location):
    return HTTPError(SHORT, 302, 'Found', {'Location': location}, None)


class BilibiliLinks(unittest.TestCase):
    def test_canonical_video_and_page(self):
        expected = links.Link('B站', VIDEO_ID, WATCH)
        for value in (WATCH, WATCH + '&t=90s', 'm.bilibili.com/video/BV1Test00001?p=2',
                      '分享「www.bilibili.com/video/bv1Test00001/?from=share&amp;p=2」'):
            with self.subTest(value=value):
                self.assertEqual(links.parse(value), expected)
        self.assertEqual(links.parse('bilibili.com/video/av321').key, 'av321-P1')

    def test_reject_ambiguous_links(self):
        for value in (WATCH + '&p=3', WATCH + '&p=', WATCH + ',' + SHORT,
                      SHORT + '，' + WATCH, WATCH + ' https://example.invalid/page',
                      'bilibili.com/video/av123/?p=-1', 'https://live.bilibili.com/123'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                links.parse(value)

    def test_short_link_preserves_video_page(self):
        with patch.object(links, 'build_opener') as builder:
            client = builder.return_value
            client.open.side_effect = [redirect('https://bili2233.cn/AlsoShort'),
                                       redirect(WATCH + '&from=share')]
            self.assertEqual(links.expand(links.parse(SHORT)), links.parse(WATCH))
            self.assertEqual(client.open.call_count, 2)

    def test_redirect_outside_bilibili_stops_before_downloading(self):
        with TemporaryDirectory() as td, patch.object(links, 'build_opener') as builder, \
                patch.object(links, '_fetch') as fetch:
            client = builder.return_value
            client.open.side_effect = redirect('https://www.youtube.com/watch?v=TestId00001')
            with self.assertRaises(ValueError):
                links.download(SHORT, lambda _: None, root=td)
            client.open.assert_called_once()
            fetch.assert_not_called()

    def test_unsupported_sources_never_start_downloads(self):
        with TemporaryDirectory() as td, patch.object(links, 'build_opener') as opener, \
                patch.object(links, '_fetch') as fetch:
            for value in ('https://youtu.be/TestId00001', 'https://example.invalid/video'):
                with self.subTest(value=value):
                    with self.assertRaises(ValueError):
                        links.download(value, root=td)
                    with self.assertRaises(ValueError):
                        with sources.temporary_video(value, fetch=fetch):
                            self.fail('unsupported input passed validation')
                    with self.assertRaises(ValueError):
                        links._command(links.Link('B站', VIDEO_ID, value))
            opener.assert_not_called()
            fetch.assert_not_called()

    def test_download_command_uses_only_required_tools(self):
        link = links.parse(WATCH + '&share_source=test')
        with patch.object(links, 'executable', side_effect=lambda name: Path(name + '.exe')) as binary:
            for audio_only in (False, True):
                args = links._command(link, audio_only=audio_only)
                self.assertEqual(args[-2:], ['--', WATCH])
                self.assertEqual(args[args.index('-f') + 1] == 'ba/b', audio_only)
                for flag in ('--no-playlist', '--ignore-config', '--no-plugin-dirs', '--no-js-runtimes'):
                    self.assertIn(flag, args)
                for flag in ('--cookies-from-browser', '--cookies', '--no-check-certificates', '--js-runtimes'):
                    self.assertNotIn(flag, args)
            self.assertEqual({call.args[0] for call in binary.call_args_list}, {'yt_dlp', 'ffmpeg'})


class BilibiliErrors(unittest.TestCase):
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
                self.assertRegex(links._explain('B站', text), pattern)

    def test_messages_do_not_replay_private_diagnostics(self):
        detail = r'X:\FixtureOnly\input.tmp https://media.example.invalid/clip?tag=hiddenMarker'
        for reason in ('unknown failure', 'HTTP Error 403: Forbidden', 'getaddrinfo failed'):
            with self.subTest(reason=reason):
                message = links._explain('B站', f'ERROR: {reason} {detail}')
                self.assertTrue(message.strip())
                for private in ('FixtureOnly', 'input.tmp', 'https://', 'example.invalid', 'hiddenMarker'):
                    self.assertNotIn(private, message)


class BilibiliTransfers(unittest.TestCase):
    def test_access_error_survives_long_format_logs(self):
        process = MagicMock()
        process.__enter__.return_value = process
        process.stdout = StringIO('ERROR: HTTP Error 403: Forbidden\n' + 'Checking format\n' * 30 +
                                  'ERROR: Requested format is not available\n')
        process.wait.return_value = 1
        with TemporaryDirectory() as td, patch.object(links, 'executable', side_effect=str), \
                patch.object(links.subprocess, 'Popen', return_value=process) as start:
            with self.assertRaisesRegex(RuntimeError, '403'):
                links._fetch(links.parse(WATCH), Path(td), lambda _: None)
            start.assert_called_once()

    def test_older_video_records_never_fetch_another_platform(self):
        origin = dict(method='download', site='B站', id=VIDEO_ID, url=WATCH)
        self.assertTrue(sources.can_fetch({'origin': origin}))
        for change in ({'id': 'BV1Test00001-P1'}, {'site': 'unknown'}, {'method': 'local'},
                       {'site': 'YouTube', 'url': 'https://youtu.be/TestId00001', 'id': 'TestId00001'},
                       {'url': 'https://example.invalid/watch?v=TestId00001'}):
            self.assertFalse(sources.can_fetch({'origin': {**origin, **change}}))


class BilibiliSources(unittest.TestCase):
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
                with sources.temporary_video(WATCH, lambda _: None, local=source) as (path, meta):
                    self.assertEqual(path, source)
                    self.assertEqual(meta['method'], 'local')
                fetch.assert_not_called()
            with self.assertRaises(ValueError):
                with sources.temporary_video(WATCH, lambda _: None, fetch=lambda *a, **kw: (source, {})):
                    self.fail('A file outside the job directory must never be accepted')
            self.assertEqual(source.read_bytes(), b'fixture')


if __name__ == '__main__':
    unittest.main()
