"""Regression coverage for the Windows build, preferences, PCM and local logs."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'app'),str(ROOT/'packaging')]
from engine import read_stereo
from report_privacy import redacted,error_report
from responses import Settings,APIError
import numpy as np


def stereo(source):
    raw=io.BytesIO()
    with wave.open(raw,'wb') as f:
        f.setparams((2,2,44100,0,'NONE','not compressed'))
        f.writeframes(source)
    return raw.getvalue()


class Blocks(unittest.TestCase):
    def test_bit_equivalent_to_whole_recording(self):
        values=np.arange(-32768,32768,dtype=np.int16)
        source=np.r_[values,values[::-1],values[:6]]
        reference=source.astype(np.float32).reshape((-1,2))/32768
        for n in (1,7,2048,65536,65539,2**19):
            with self.subTest(block=n),wave.open(io.BytesIO(stereo(source.tobytes()))) as reader:
                result=read_stereo(reader,n)
                self.assertEqual(result.dtype,np.float32)
                self.assertTrue(result.flags.c_contiguous)
                self.assertEqual(result.tobytes(),reference.tobytes())

    def test_empty_truncated_and_unexpected_layout(self):
        for f in (stereo(b''),stereo(bytes(40))[:-1],stereo(bytes(40))[:-4]):
            with wave.open(io.BytesIO(f)) as r,self.assertRaises(ValueError):
                read_stereo(r,3)
        for change in ('getnchannels','getsampwidth','getframerate'):
            with wave.open(io.BytesIO(stereo(bytes(8)))) as r,patch.object(r,change,return_value=0):
                with self.assertRaises(ValueError):read_stereo(r)
        with wave.open(io.BytesIO(stereo(bytes(8)))) as r,self.assertRaises(ValueError):
            read_stereo(r,0)

    def test_read_size_is_bounded(self):
        size=65536*4+13
        with wave.open(io.BytesIO(stereo(bytes(size*4)))) as r,patch.object(r,'readframes',wraps=r.readframes) as read:
            result=read_stereo(r)
        self.assertEqual(result.shape,(size,2))
        self.assertEqual([a.args[0] for a in read.call_args_list],[65536]*4+[13])


class Local(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(dir=ROOT/'.build')
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)

    def test_corrupt_optional_fields_do_not_break_old_profile(self):
        from ui.main import desktop_preferences
        dummy=self.base/'desktop.json'
        content={'output':['bad'],'sheet':None,'vision':False,'waterfall':False,
                 'cloud_music':'false','imports':[0,str(self.base),{},'ab\0c',True],
                 'device':[],'theme':'dark','keep':45}
        dummy.write_text(json.dumps(content),encoding='utf8')
        value=desktop_preferences(dummy)
        self.assertFalse(value['sheet'])
        self.assertEqual(value['imports'],[str(self.base)])
        for k in ('output','cloud_music','device'):self.assertNotIn(k,value)
        self.assertEqual((value['theme'],value['keep']),('dark',45))
        self.assertEqual(json.loads(dummy.read_text(encoding='utf8')),content)
        dummy.write_text('[[',encoding='utf8')
        self.assertEqual(desktop_preferences(dummy),{'sheet':True})

    def test_existing_independent_data_settings_preserved(self):
        from ui.main import desktop_preferences
        prefs=self.base/'desktop.json'
        initial=dict(device='cpu',output=str(self.base/'Library with spaces'),imports=[str(self.base)],
                     vision=False,waterfall=True,sheet=True,theme='dark',cloud_music=False,reuse=True)
        prefs.write_text(json.dumps(initial),encoding='utf-8-sig')
        self.assertEqual(desktop_preferences(prefs),initial)

    def test_no_implicit_enable_on_configuration_damage(self):
        from ui.api import configuration
        import responses
        p=self.base/'responses.json'
        with patch.object(responses,'SETTINGS',p):
            for contents in ('[', '{"enabled":"false"}', '['*2000+']'*2000):
                p.write_text(contents,encoding='utf8')
                self.assertFalse(configuration().enabled)
            for kwargs in (dict(timeout=True),dict(request_limit=True),dict(enabled=1)):
                with self.assertRaises(APIError):Settings(**kwargs).validate()

    def test_diagnostic_omits_details(self):
        items=[r'C:\Users\local-fixture\private song\main.py',r'F:\\local-fixture\\song.wav',
               r'\\local-fixture\archive\user',r'/home/local-fixture/user',
               'Authorization: Bearer local-fixture', 'Cookie: local-fixture=123',
               '{"api_key":"local-fixture"}','https://example.invalid/local-fixture?a=1',
               'local-fixture@example.invalid','sk-'+'local-fixture'*3]
        for item in items:
            self.assertNotIn('local-fixture',redacted(item))
        try:
            raise RuntimeError('cannot read '+items[0])
        except RuntimeError:
            message=error_report()
        self.assertIn('RuntimeError: cannot read',message)
        self.assertNotIn('local-fixture',message)
        self.assertNotIn(str(ROOT),message)

    def test_unapproved_group_or_version_blocks_build(self):
        from release import compare_lock,fingerprint
        p=self.base/'lock.json'
        facts=fingerprint({'app':{'files':1,'sha256':'abc'}})
        p.write_text(json.dumps(facts),encoding='utf8')
        compare_lock(facts,p)
        for replacement in (dict(version='0.0.0'),dict(groups={}),dict(inputs={})):
            with self.assertRaises(ValueError):compare_lock(dict(facts,**replacement),p)

    def test_only_three_verified_files_allowed(self):
        from release import SETUP,NOTES,HASHES,notes,checksums,sha256,verify_public
        setup=self.base/SETUP
        setup.write_bytes(b'test binary')
        (self.base/NOTES).write_bytes(notes())
        (self.base/HASHES).write_bytes(checksums(self.base))
        digest=sha256(setup)
        extra=self.base/'not-reviewed'
        extra.write_bytes(b'x')
        with self.assertRaises(ValueError):verify_public(self.base,digest)
        extra.unlink()
        setup.write_bytes(b'another test binary')
        (self.base/HASHES).write_bytes(checksums(self.base))
        with self.assertRaises(ValueError):verify_public(self.base,digest)
        (self.base/NOTES).write_bytes(b'altered notes')
        (self.base/HASHES).write_bytes(checksums(self.base))
        with self.assertRaises(ValueError):verify_public(self.base,sha256(setup))

    @unittest.skipUnless(os.name=='nt','Requires Windows PE resources')
    def test_original_icon_all_sizes(self):
        from check_icons import check_icons
        from product import PRODUCT
        icon=ROOT/'packaging/icon.ico'
        launcher=ROOT/(PRODUCT+'.exe')
        if not launcher.is_file():self.skipTest('Build the workspace first')
        check_icons(icon,launcher)


if __name__=='__main__':
    unittest.main()
