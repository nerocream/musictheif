"""Exercise the installer codec with synthetic bytes only."""
import hashlib
import json
from pathlib import Path
import random
import struct
import sys
from tempfile import TemporaryDirectory
import unittest
import zlib

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'packaging'))
import model_pack as pack
import restore_model as codec
import stage


class WeightLayout(unittest.TestCase):
    def test_preserve_bit_patterns_and_tails(self):
        # Exercise every possible sign/exponent pair, including NaNs, infinities,
        # negative zero and denormals, without ever parsing floats.
        all_pairs=b''.join(struct.pack('<H',i) for i in range(65536))
        for width in (2,4):
            blob=all_pairs if width==2 else b''.join(b'\x19\xec'+all_pairs[i:i+2] for i in range(0,len(all_pairs),2))
            for offset in range(width):
                for remainder in range(width):
                    data=b'\x12'*offset+blob+b'\xf7'*remainder
                    encoded=pack.transform(data,width,offset)
                    self.assertEqual(codec.decode(encoded,len(data),width,offset),data)

    def test_varied_blocks(self):
        rng=random.Random(9)
        for raw in (b'A',b'w'*511,rng.randbytes(1023),bytes(59590),
                    b'ONX'+b'\x01\x02\x80\x3f'*8000+b'\0'):
            mode,start,payload=pack.encode(raw)
            self.assertLessEqual(len(payload),len(raw))
            self.assertEqual(codec.decode(payload,len(raw),mode,start),raw)

    def test_invalid_blocks(self):
        raw=b'X'*128
        compressed=zlib.compress(raw)
        for args in [(raw,127,0,0),(raw,128,0,1),(raw,128,9,0),
                     (compressed+b'a',128,1,0),(compressed,125,1,0),
                     (compressed,129,1,0),(compressed[:-1],128,1,0),
                     (raw,128,2,2),(raw,128,4,4),(b'',4,4,0)]:
            with self.assertRaises((ValueError,zlib.error)):codec.decode(*args)

    def setUp(self):
        folder=TemporaryDirectory(dir=ROOT/'.build')
        self.addCleanup(folder.cleanup)
        self.base=Path(folder.name)
        self.out=self.base/'data0.mwt'
        self.src=self.base/'测试 模型.onnx'

    def build(self):
        data=b'\0'*codec.BLOCK+random.Random(10).randbytes(codec.BLOCK)+b'\x13\x00\xff'
        self.src.write_bytes(data)
        digest=hashlib.sha256(data).hexdigest()
        pack.make(self.src,self.out,digest)
        return data,digest

    def test_restore_full_and_short_last_block(self):
        data,digest=self.build()
        self.assertLess(self.out.stat().st_size,len(data))
        codec.restore(self.out,len(data),digest)
        self.assertEqual(self.out.read_bytes(),data)
        self.assertFalse(list(self.base.glob('*.tmp')))

    def test_damage_does_not_replace_file_or_leave_debris(self):
        data,digest=self.build()
        packed=self.out.read_bytes()
        size=len(data)
        wrong=codec.MAGIC+codec.HEADER.pack(0,0,codec.BLOCK+1)
        for blob,n,d in ((b'',size,digest),(packed[:5],size,digest),(wrong,size,digest),
                         (packed[:-1],size,digest),(packed+b'\0',size,digest),
                         (packed,size,'f'*64),(packed,0,digest),(packed,codec.LIMIT+1,digest),
                         (packed,size+1,digest),(packed[1:],size,digest)):
            self.out.write_bytes(blob)
            with self.assertRaises((ValueError,zlib.error)):codec.restore(self.out,n,d)
            self.assertEqual(self.out.read_bytes(),blob)
            self.assertFalse(list(self.base.glob('*.tmp')))

    def test_modified_source_is_rejected(self):
        self.src.write_bytes(b'changed')
        with self.assertRaises(ValueError):pack.make(self.src,self.out,'0'*64)

    def test_install_plan_pins_models_outside_the_app_until_verified(self):
        data,digest=self.build()
        rel=Path('models/DuET/model.safetensors')
        pack.write_plan([(rel,self.out,len(data),digest)],self.base,self.base)
        plan=(self.base/'models.iss').read_text(encoding='utf-8-sig')
        self.assertIn('Hash: "'+digest+'"',plan)
        self.assertIn('DestDir: "{tmp}"',plan)
        self.assertIn('external ignoreversion',plan)
        self.assertIn('ExternalSize: '+str(len(data)),plan)
        self.assertIn('\\'+str(rel)+'"',plan)
        self.assertNotIn('RememberProgramFile',plan)
        self.assertLess(plan.index('recursesubdirs'),plan.index('RestoreModel('))
        self.assertIn('compact-files.txt',plan)
        compact=(self.base/'compact-files.txt').read_text(encoding='utf-8-sig')
        self.assertEqual(compact.splitlines(),['100\t'+self.src.name])
        self.assertLess(plan.index('RestoreModel('),plan.index('ClearModel('))

    def test_component_manifest_only_changes_the_decoder(self):
        dev=json.loads((ROOT/'config/components.json').read_text(encoding='utf8'))
        release=json.loads(stage.release_components())
        media=release.pop('ffmpeg')
        old=dev.pop('ffmpeg')
        self.assertEqual(release,dev)
        self.assertEqual(old['version'],media['version'])
        self.assertEqual(old['path'],media['path'])
        with (stage.MEDIA/'ffmpeg.exe').open('rb') as f:
            self.assertEqual(hashlib.file_digest(f,'sha256').hexdigest(),media['sha256'])


if __name__=='__main__':unittest.main()
