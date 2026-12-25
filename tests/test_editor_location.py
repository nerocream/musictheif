"""The editor's private resource alias must never affect project files."""
import io
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock,patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'app'))
import editor_location as location


@unittest.skipUnless(sys.platform=='win32','Windows resource location')
class EditorLocation(unittest.TestCase):
    def setUp(self):
        self.binary=ROOT/'tools/mscore-dist/MuseScore 4/bin/MuseScore4.exe'

    def test_multibyte_boundaries(self):
        self.assertFalse(location.affected('A'*130+' with spaces'))
        self.assertFalse(location.affected('测'*9+' with spaces'))
        self.assertTrue(location.affected('测'*10))
        self.assertTrue(location.affected('abc中def'*12))

    def test_no_alias_for_normal_path(self):
        with patch.object(location,'affected',return_value=False),patch.object(location,'mkdtemp') as temp:
            with location.editor_location(self.binary) as actual:
                self.assertEqual(actual,self.binary.resolve())
            temp.assert_not_called()

    def test_short_name_avoids_creating_link(self):
        alias=Path('short')/'editor.exe'
        with patch.object(location,'affected',return_value=True),patch.object(location,'_short_name',return_value=alias), \
                patch.object(location,'mkdtemp') as temp:
            with location.editor_location(self.binary) as actual:self.assertEqual(actual,alias)
            temp.assert_not_called()

    def test_no_junction_privilege_reports_action_and_cleans_empty_folder(self):
        before=set((ROOT/'.build').glob('ms-path-*'))
        from tempfile import mkdtemp
        with patch.object(location,'affected',side_effect=[True,False]),patch.object(location,'_short_name',return_value=None), \
                patch.object(location,'mkdtemp',side_effect=lambda **kw:mkdtemp(dir=ROOT/'.build',**kw)), \
                patch('_winapi.CreateJunction',side_effect=PermissionError):
            with self.assertRaisesRegex(OSError,'曲库无需移动'):
                with location.editor_location(self.binary):self.fail('invalid path')
        self.assertEqual(before,set((ROOT/'.build').glob('ms-path-*')))

    def test_interactive_path_only_depends_on_program(self):
        project=ROOT/('乐谱'*14+'.mscz')
        with patch.object(location,'affected',return_value=False) as check,patch('subprocess.Popen') as popen:
            location.launch_editor(self.binary,project,{})
            check.assert_called_once_with(self.binary.resolve())
            popen.assert_called_once_with([self.binary.resolve(),project.resolve()],env={})

    def test_helper_reports_start_or_failure(self):
        project=ROOT/'example.mscz'
        for reply in (b'1',b''):
            proc=Mock(stdout=io.BytesIO(reply))
            with patch.object(location,'affected',return_value=True),patch('subprocess.Popen',return_value=proc) as popen:
                if reply:self.assertIs(location.launch_editor(self.binary,project,{}),proc)
                else:
                    with self.assertRaises(OSError):location.launch_editor(self.binary,project,{})
                command=popen.call_args.args[0]
                self.assertEqual(command[-1],project.resolve())
                self.assertIn('-I',command)
                self.assertNotIn('shell',popen.call_args.kwargs)


if __name__=='__main__':unittest.main()
