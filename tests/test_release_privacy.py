"""Fail-closed publishing and API regressions. All credentials and profiles are synthetic."""
from contextlib import redirect_stdout
import gzip
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'app'),str(ROOT/'packaging')]
import release_audit as audit
from responses import APIError,Client,Settings,endpoint_url,read_settings,save_settings
from vision.cloud import VisionCloud


class Privacy(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory(dir=ROOT/'.build')
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.file=self.base/'prefs'/'responses.json'

    def test_new_install_no_credential_lookup(self):
        with patch('credentials.read_key',side_effect=AssertionError('unexpected key access')):
            settings=read_settings(self.file)
            self.assertEqual((settings.endpoint,settings.model,settings.enabled),('','',False))
            self.assertFalse(VisionCloud({},lambda _:None,settings).active)
            self.assertFalse(self.file.exists())

    def test_no_key_in_fields_or_error(self):
        secret='sk-'+'D'*42
        for value in ('https://example.invalid/v1/'+secret,
                      'https://example.invalid/v1/%73%6B%2D'+'D'*42,
                      'https://example.invalid/v1?api-version=1&api-version=1',
                      'https://example.invalid/v1?api-version='+secret,
                      'https://example.invalid/v1?api-version=token%2Fvalue'):
            with self.assertRaises(APIError) as error:endpoint_url(value)
            self.assertNotIn(secret,str(error.exception))
        for model,key in (('edge/'+secret,''),('fake-secret-value','fake-secret-value'),
                          ('Bearer '+secret,'')):
            with patch('credentials.store_key') as store:
                with self.assertRaises(APIError) as error:
                    save_settings(Settings(endpoint='https://example.invalid/v1',model=model),key,self.file)
                self.assertFalse(self.file.exists())
                store.assert_not_called()
                self.assertNotIn(model,str(error.exception))
        self.assertEqual(endpoint_url('https://example.invalid/responses?api-version=2025-04-01-preview'),
                         'https://example.invalid/responses?api-version=2025-04-01-preview')

    def test_failed_save_leaves_no_plaintext_or_partial_configuration(self):
        s=Settings(endpoint='https://example.invalid',model='local-test')
        stored=save_settings(s,path=self.file)
        with patch('credentials.store_key',side_effect=OSError('test')):
            with self.assertRaises(OSError):save_settings(Settings(endpoint='https://two.invalid'),'test-only',self.file)
        self.assertEqual(read_settings(self.file),stored)
        self.assertEqual(list(self.file.parent.iterdir()),[self.file])

    def test_models_never_offer_an_echoed_credential(self):
        secret='fixture-secret-id'
        c=Client(Settings(endpoint='https://example.invalid'),secret)
        ids=['allowed','allowed',secret,'a/'+secret,'sk-'+'y'*30,'ghp_'+'Q'*40]
        with patch.object(c,'_request',return_value={'data':[{'id':i} for i in ids]}):
            self.assertEqual(c.models(),['allowed'])

    def test_binary_utf16_and_archive_canaries_and_redacted_report(self):
        private='不可公开的测试路径'
        marker='not-real-local-test-host'
        needles=audit._variants(private)|audit._variants(marker)
        directory=self.base/'tools'
        directory.mkdir()
        for i,encoding in enumerate(('utf8','utf-16le','utf-16be','gb18030')):
            (directory/f'fixture{i}.dll').write_bytes(b'\0'+private.encode(encoding)+b'\xff')
        (directory/'debug.bin').write_bytes(b'\0sk-'+b'k'*60+b'\0')
        (directory/'scratch.bin').write_bytes(('sk-'+'a'*60).encode('utf-16le'))
        (directory/'generated.json').write_text(marker)
        with gzip.open(directory/'track.gz','wb') as stream:stream.write(private.encode())
        with zipfile.ZipFile(directory/'objects.pt','w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('record',private.encode('utf-16le'))
        result=audit.Audit(needles).inspect(self.base)
        required={audit.digest_id(p.relative_to(self.base)) for p in directory.iterdir()
                  if p.suffix not in ('.gz','.pt')}
        self.assertTrue(required.issubset(result.problems['binary identity or credential']))
        self.assertEqual(len(result.problems['compressed identity or credential']),2)
        report=StringIO()
        with redirect_stdout(report),self.assertRaises(ValueError):result.finish()
        self.assertNotIn(private,report.getvalue())
        self.assertNotIn(marker,report.getvalue())

    def test_layout_failures(self):
        for name in ['output/project', 'app/.env.local','runtime/Lib/site-packages/cache/uv_cache.json',
                     'tools/id_rsa','models/old.pdf','app/test.mid','tools/recent/history',
                     'config/desktop.json','runtime/Lib/site-packages/code.pth',
                     'tools/trace.log','app/sneaky.svg:stream','tools/../source']:
            with self.subTest(name=name):self.assertTrue(list(audit.path_issues(Path(name))))
        self.assertFalse(list(audit.path_issues(Path('app/credentials.py'))))

    def test_code_scan_and_public_vendor_paths(self):
        r=audit.Audit({b'local-only-canary'})
        for value in [b'D:\\Users\\Sample\\Cache\\token.txt',b'Authorization: Bearer fake-token-012345',
                      b'http://b23.tv/fake-token',b'x@example.org',b'debug=local-only-canary']:
            before=len(r.problems)
            r.text(Path('app/test.py'),value)
            self.assertGreater(len(r.problems),before)
        self.assertIn(b'local-only-canary',audit.ast_values(b"TEST='local-\\x6fnly-canary'"))

    def test_clean_payload_and_fingerprint_changes(self):
        (self.base/'app').mkdir()
        p=self.base/'app/main.py'
        p.write_text("TITLE='Music'"+'\n')
        a=audit.Audit({b'local-canary'}).inspect(self.base)
        self.assertFalse(a.problems)
        p.write_text("TITLE='Song!'"+'\n')
        other=audit.Audit({b'local-canary'}).inspect(self.base)
        self.assertNotEqual(a.inventory(),other.inventory())


if __name__=='__main__':
    unittest.main()
