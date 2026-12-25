"""Optional visual analysis and conservative matching of link imports, fully offline."""
import os
import sys
import unittest
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
from engine import NO_WINDOW,executable,fingerprint
from links import _command,_probe,parse
from sources import temporary_video,verify_again
from reuse import stream_identity
from pipeline import retry_vision
from fingering.review import save_json


URL='https://www.youtube.com/watch?v=TestId00003'
CLIP=ROOT/'tests/春日小练习.mp4'


def fetch_audio(url,emit,root,*,audio_only):
    assert url==URL and audio_only
    path=root/'clip.mkv'
    subprocess.run([executable('ffmpeg'),'-v','error','-nostdin','-i',CLIP,
                    '-map','0:a:0','-c','copy',path],creationflags=NO_WINDOW,check=True)
    return path,dict(method='download',id='TestId00003',site='YouTube',url=URL,
                     title='example',sha256=fingerprint(path))


class OptionalVision(unittest.TestCase):
    def test_prefer_audio(self):
        with patch('links.executable',side_effect=lambda name: name):
            for url in (URL,'https://www.bilibili.com/video/BV1Test00004/'):
                for only in (True,False):
                    cmd=_command(parse(url),audio_only=only)
                    fmt=cmd[cmd.index('-f')+1]
                    self.assertEqual(only,fmt=='ba/b')
                    self.assertIn('--no-playlist',cmd)
                    self.assertIn('--ignore-config',cmd)

    def test_audio_then_full(self):
        original=fingerprint(CLIP)
        with temporary_video(URL,lambda _:None,fetch=fetch_audio,audio_only=True) as (path,info):
            self.assertTrue(info['temporary'] and info['audio_only'] and info['audio_sha256'])
            self.assertNotIn('stream_sha256',info)
            self.assertTrue(stream_identity(path,audio_only=True))
            self.assertIsNone(stream_identity(path))
            _probe(path,audio_only=True)
            with self.assertRaises(ValueError):
                _probe(path)
            verify_again(CLIP,info)
            with self.assertRaisesRegex(ValueError,'音轨已改变'):
                verify_again(CLIP,dict(info,audio_sha256='0'*64))
            with self.assertRaisesRegex(ValueError,'音轨已改变'):
                verify_again(CLIP,dict(info,audio_sha256=''))
        self.assertFalse(path.parent.exists())
        self.assertEqual(original,fingerprint(CLIP))

    def test_local_files_and_cleanup(self):
        digest=fingerprint(CLIP)
        with self.assertRaisesRegex(RuntimeError,'cancel'):
            with temporary_video(URL,lambda _:None,fetch=fetch_audio,audio_only=True) as (temp,_):
                raise RuntimeError('cancel')
        self.assertFalse(temp.parent.exists())
        with self.assertRaises(ValueError):
            with temporary_video(URL,lambda _:None,fetch=lambda *a,**kw:(CLIP,{})):
                self.fail()
        with temporary_video(URL,lambda _:None,local=CLIP,audio_only=True) as (path,info):
            self.assertEqual(path,CLIP)
            self.assertFalse(info.get('temporary'))
        self.assertEqual(fingerprint(CLIP),digest)

    def test_reclaim_and_resume_audio(self):
        from threading import Event
        from pianoplayer import Player
        idle=Event()
        notes=[]
        errors=[]
        class Piano:
            def connect(self):pass
            def press(self,channel,key,value):notes.append(key)
            def lift(self,channel,key):pass
            def close(self):idle.set()
        player=Player(errors.append,factory=Piano)
        player.IDLE_RELEASE=.05
        try:
            for k in (60,61):
                idle.clear()
                player.preview([k],duration=.08)
                self.assertTrue(idle.wait(2))
            self.assertEqual(notes,[60,61])
            self.assertFalse(errors)
        finally:
            player.close()

    def test_small_memory_keeps_analysis_sequential(self):
        from types import SimpleNamespace
        from pipeline import can_overlap
        from vision.stream import capacity
        from vision.pianolite import _batch_size
        with patch('compute.memory_tight',return_value=True),patch('vision.stream.memory_tight',return_value=True), \
                patch('vision.pianolite.memory_tight',return_value=True):
            self.assertFalse(can_overlap('cuda'))
            self.assertFalse(can_overlap('cpu'))
            self.assertEqual(capacity(SimpleNamespace(identity=False,size=(1920,1080)),'cuda'),(1,1))
            # Low memory may slow preparation but must not change BF16 predictions.
            self.assertEqual(_batch_size('cuda'),6)
            self.assertEqual(_batch_size('cpu'),1)
        with patch('vision.pianolite.memory_tight',return_value=False):
            self.assertEqual(_batch_size('cuda'),6)

    def test_changed_source(self):
        with TemporaryDirectory() as t:
            root=Path(t)
            source=root/'piano.mp4'
            shutil.copyfile(CLIP,source)
            stat=source.stat()
            save_json(root/'run.json',dict(source=str(source),source_stamp=[stat.st_size,stat.st_mtime_ns]))
            with source.open('ab') as out:out.write(b'different')
            with self.assertRaisesRegex(ValueError,'视频已更改'):
                retry_vision(root,base=root/'results',cloud=False)
            self.assertFalse((root/'results').exists())


if __name__=='__main__':unittest.main()
