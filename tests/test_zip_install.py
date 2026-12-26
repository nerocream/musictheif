"""Offline Windows ZIP installation contracts. Only synthetic files and local mocks."""
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
with patch.dict(sys.modules, {'torch': None, 'PySide6': None, 'zip_duet': None}):
    import install_windows as setup
    import start_windows as launcher
import zip_duet as duet
import components
from urllib.error import HTTPError, URLError


class Downloads(unittest.TestCase):
    def test_transient_failure_is_retried(self):
        with patch.object(components, 'prepare', side_effect=[URLError('offline'), None]) as get, \
                patch.object(components.time, 'sleep') as wait:
            components.prepare_with_retry('model', 'filename', 'digest')
            self.assertEqual(get.call_count, 2)
            wait.assert_called_once()

    def test_denied_request_and_bad_hash_are_not_retried(self):
        for error in (HTTPError('https://example.invalid', 403, 'Denied', {}, None),
                      ValueError('hash mismatch')):
            with patch.object(components, 'prepare', side_effect=error) as get, \
                    self.assertRaises(type(error)):
                components.prepare_with_retry('model', 'filename', 'digest')
            get.assert_called_once()

    def test_finished_installation_does_not_touch_unrelated_files(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            cache = root / '.setup'
            cache.mkdir()
            for name in ('unrelated.zip', 'duet.zip'):
                (cache / name).write_bytes(b'test')
            with patch.object(setup, 'ROOT', root), patch.object(setup, 'READY', root / 'ok'), \
                    patch.object(setup, 'state', return_value={'test': True}):
                setup.finish()
            self.assertTrue((cache / 'unrelated.zip').exists())
            self.assertFalse((cache / 'duet.zip').exists())

    def test_bilibili_install_uses_only_the_pinned_downloader_and_shared_ffmpeg(self):
        self.assertEqual(components.GROUPS['links'], ('yt_dlp',))
        self.assertIn('ffmpeg', components.GROUPS['audio'])
        self.assertEqual({k for group in components.GROUPS.values() for k in group},
                         set(components.MANIFEST))
        tool = components.MANIFEST['yt_dlp']
        self.assertEqual(components.DOWNLOADS[tool['path']]['hash'], tool['sha256'])
        self.assertFalse(any(path.lower().endswith(('/deno.zip', '/deno.exe'))
                             for path in components.DOWNLOADS))

    def test_zip_bootstrap_does_not_require_a_git_checkout(self):
        files = setup.sources(setup.SOURCE)
        self.assertIn('scripts/start_windows.py', files)
        self.assertIn('app/gui.py', files)
        self.assertNotIn('preferences/responses.json', files)
        cmd = (setup.SOURCE / '一键安装.cmd').read_bytes()
        self.assertNotIn(b'\n', cmd.replace(b'\r\n', b''))
        self.assertNotIn(b'git clone', cmd)


class Installer(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def test_source_whitelist_and_damaged_application(self):
        src = self.root / '源 文件'
        names = set(setup.PINS + setup.EXTRA) | {'app/gui.py'}
        excluded = {'preferences/desktop.json', 'preferences/responses.json', 'output/run.json',
                    'input/performance.mid', '.env', 'app/local.log', 'config/desktop.json'}
        self.assertTrue(names.isdisjoint(excluded))
        for name in names | excluded:
            path = src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'')
        rows = [['app/gui.py', 0, sha256(b'').hexdigest()]]
        fingerprint = sha256(json.dumps(rows, separators=(',', ':')).encode()).hexdigest()
        lock = {'version': setup.VERSION, 'groups': {'app': {'sha256': fingerprint}},
                'inputs': {'icon.ico': sha256(b'').hexdigest()}}
        (src / 'packaging/public.lock.json').write_text(json.dumps(lock), encoding='utf8')
        target = self.root / 'installed'
        setup.copy_source(src, target)
        self.assertEqual({p.relative_to(target).as_posix() for p in target.rglob('*')
                          if p.is_file()}, names)
        (src / 'app/gui.py').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            setup.copy_source(src, target)
        self.assertEqual((target / 'app/gui.py').read_bytes(), b'')

    def test_interrupted_update_restores_the_complete_previous_code(self):
        names = ['app/new.py', 'app/worker.py', 'app/pipeline.py']
        src = self.root / 'source'
        (src / 'app').mkdir(parents=True)
        for name in names:
            (src / name).write_bytes(b'next')
        for fault in ('copy', 'replace', 'ok'):
            with self.subTest(fault=fault):
                root = self.root / fault
                (root / 'app').mkdir(parents=True)
                for name in names[1:]:
                    (root / name).write_bytes(b'previous')
                (root / 'unrelated.txt').write_bytes(b'keep')
                copy = setup.shutil.copyfile
                replace = setup.os.replace

                def stage(source, dest, **kwargs):
                    if fault == 'copy' and source == src / names[-1]:
                        raise OSError('disk full')
                    return copy(source, dest, **kwargs)

                def publish(source, dest):
                    if fault == 'replace' and dest == root / names[-1]:
                        raise PermissionError('busy file')
                    return replace(source, dest)

                with patch.object(setup, 'sources', return_value=names), \
                        patch.object(setup.shutil, 'copyfile', side_effect=stage), \
                        patch.object(setup.os, 'replace', side_effect=publish):
                    if fault == 'ok':
                        setup.copy_source(src, root)
                    else:
                        with self.assertRaises(OSError):
                            setup.copy_source(src, root)
                self.assertEqual((root / 'unrelated.txt').read_bytes(), b'keep')
                self.assertFalse(list(root.glob('.update-*')))
                self.assertEqual((root / names[0]).exists(), fault == 'ok')
                for name in names[1:]:
                    expected = b'next' if fault == 'ok' else b'previous'
                    self.assertEqual((root / name).read_bytes(), expected)

    def test_check_uses_disposable_profile_and_requires_success_marker(self):
        with patch.object(setup, 'ROOT', self.root), patch.object(setup, 'run') as run:
            with self.assertRaises(RuntimeError):
                setup.validate()
            env = run.call_args.kwargs['env']
            scratch = Path(env['PIANOSCORE_DATA'])
            self.assertEqual(scratch.parent, self.root)
            self.assertFalse(scratch.exists())
            self.assertEqual(env['QT_QPA_PLATFORM'], 'offscreen')
            self.assertIn('--self-check', run.call_args.args)
            self.assertIn('-I', run.call_args.args)

    def test_offline_data_location(self):
        preferred, old = self.root / 'YinYueXiaoTou', self.root / 'ShiPu'
        self.assertEqual(launcher.data_dir(self.root), preferred)
        (old / 'output').mkdir(parents=True)
        self.assertEqual(launcher.data_dir(self.root), old)
        preferred.mkdir()
        self.assertEqual(launcher.data_dir(self.root), preferred)


class DuetSource(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / '.setup/duet.zip'
        self.archive.parent.mkdir()
        self.urlopen = self.enterContext(patch.object(duet, 'urlopen', side_effect=AssertionError))
        self.enterContext(patch.object(duet, 'sleep'))

    @staticmethod
    def archive_bytes(comment=duet.COMMIT):
        buf = BytesIO()
        with ZipFile(buf, 'w') as z:
            z.comment = comment.encode('ascii')
            for name in sorted(duet.FILES | {'demo/ignore.txt'}):
                z.writestr(f'DuET-{duet.COMMIT}/{name}', name.encode())
        return buf.getvalue()

    def test_rejects_wrong_commit_and_changed_content(self):
        for content in (self.archive_bytes('0' * 40), self.archive_bytes(), b'not a zip'):
            with self.subTest(size=len(content)), self.assertRaises(ValueError):
                self.archive.write_bytes(content)
                duet.prepare_duet(self.root)
            self.assertFalse((self.root / 'tools/DuET').exists())
        self.urlopen.assert_not_called()

    def test_verified_cache_skips_demo_and_rechecks_existing_files(self):
        self.archive.write_bytes(self.archive_bytes())
        digest = sha256(b''.join(n.encode() + b'\0' + sha256(n.encode()).digest()
                                 for n in sorted(duet.FILES))).hexdigest()
        with patch.object(duet, 'TREE_SHA256', digest):
            target = duet.prepare_duet(self.root)
            self.assertFalse((target / 'demo').exists())
            self.assertEqual(duet.prepare_duet(self.root), target)
            (target / 'pyproject.toml').write_bytes(b'changed')
            with self.assertRaises(ValueError):
                duet.prepare_duet(self.root)
            self.assertEqual((target / 'pyproject.toml').read_bytes(), b'changed')
        self.urlopen.assert_not_called()

    def test_blocked_download_leaves_no_partial_install(self):
        self.urlopen.side_effect = OSError('offline')
        with self.assertRaises(RuntimeError):
            duet.prepare_duet(self.root)
        self.assertEqual(self.urlopen.call_count, 3)
        self.assertFalse(self.archive.exists())
        self.assertFalse((self.root / 'tools/DuET').exists())


if __name__ == '__main__':
    unittest.main()
