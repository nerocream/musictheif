"""Exercise the actual desktop arguments against both real engine signatures, offline."""
import io
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
import pipeline
import worker
from ui.job_request import desktop_options,request_bytes


class TaskContract(unittest.TestCase):
    def dispatch(self,source,prefs,**extra):
        request=dict(src=str(source),base='scores',**desktop_options(prefs,extra))
        data=SimpleNamespace(buffer=io.BytesIO(request_bytes(request)))
        with patch.object(worker,'own_children'),patch.object(sys,'stdin',data), \
                patch.object(worker,'send') as send, \
                patch.object(pipeline,'process',autospec=True,return_value='new') as run, \
                patch.object(pipeline,'retry_vision',autospec=True,return_value='revised') as retry:
            worker.main()
        retrying=extra.get('action')=='retry'
        target,unused=(retry,run) if retrying else (run,retry)
        target.assert_called_once()
        unused.assert_not_called()
        send.assert_called_once_with('done','revised' if retrying else 'new')
        args,kwargs=target.call_args
        self.assertEqual(args,(str(source),))
        self.assertTrue(callable(kwargs.pop('emit')))
        self.assertEqual(kwargs.pop('base'),'scores')
        self.assertNotIn('audio_format',kwargs)
        return kwargs

    def test_isolated_command_line_finds_its_own_modules(self):
        script=Path(pipeline.__file__).resolve()
        result=subprocess.run([sys.executable,'-I','-B','-X','utf8',script,'--help'],
                              capture_output=True,timeout=30)
        self.assertEqual(result.returncode,0,result.stderr.decode('utf8','replace'))
        self.assertIn(b'--retry-vision',result.stdout)

    def test_current_and_retired_desktop_requests(self):
        prefs=dict(vision=False,waterfall=True,sheet=False,feedback=True,reuse=False,
                   cloud_music=False,compare=True,device='cpu',audio_format='wav',other_preference=True)
        expected={k:v for k,v in prefs.items() if k not in ('audio_format','other_preference')}
        for ext in ('mp3','wav','flac','mp4','mid','midi','musicxml','xml','pdf'):
            with self.subTest(ext=ext):
                src=Path('中文 (-Piano version-).'+ext)
                self.assertEqual(self.dispatch(src,prefs),expected)
                self.assertEqual(self.dispatch(src,prefs,audio_format='mp3'),expected)

    def test_paired_sources_and_extra_actions_keep_their_options(self):
        for src,extra in [
                ('one.mp3',dict(video=Path('take.mp4'),offset=-1.25)),
                ('performance.mid',dict(video=Path('clip.mkv'),offset=None)),
                ('score.pdf',dict(reference_midi=Path('take.mid'),title='练习')),
                ('roll.mp4',dict(bar_calibration={'left':0.03,'mirror':False},reuse=False)),
                ('https://www.bilibili.com/video/BV1xx411c7mD/',dict(local_copy=Path('local.mp4'))),
                ('visual.mid',dict(title='音条版',vision=False,waterfall=False))]:
            with self.subTest(src=src):
                result=self.dispatch(src,{},**extra)
                for k,v in extra.items():self.assertEqual(result[k],str(v) if isinstance(v,Path) else v)

    def test_retry_does_not_receive_new_import_flags(self):
        prefs=dict(device='cpu',compare=False,feedback=True,vision=True,cloud_music=True,sheet=True)
        self.assertEqual(self.dispatch('previous',prefs,action='retry'),dict(device='cpu',compare=False))
        extra=dict(offset=.5,calibration={'corners':[[0,0],[2,0],[2,2],[0,2]]},cloud=False)
        self.assertEqual(self.dispatch('previous',prefs,action='retry',audio_format='wav',**extra),
                         dict(device='cpu',compare=False,**extra))

    def test_invalid_payload_and_unknown_flags_fail_before_inference(self):
        with self.assertRaises(TypeError):request_bytes({'video':object()})
        with self.assertRaises(ValueError):request_bytes({'offset':float('nan')})
        with self.assertRaisesRegex(TypeError,'不兼容.*unknown_setting'):
            self.dispatch('one.mp3',{},unknown_setting=True)

    def test_internal_type_error_is_not_a_desktop_version_mismatch(self):
        data=SimpleNamespace(buffer=io.BytesIO(request_bytes({'src':'one.mp3'})))
        with patch.object(worker,'own_children'),patch.object(sys,'stdin',data), \
                patch.object(pipeline,'process',autospec=True,side_effect=TypeError('stage failed')):
            with self.assertRaisesRegex(TypeError,'^stage failed$'):worker.main()


if __name__=='__main__':
    unittest.main()
