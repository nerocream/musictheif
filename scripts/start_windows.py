"""Offline entry point. Do not invoke uv, pip, or a downloader here."""
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[1]


def data_dir(local: Path) -> Path:
    preferred = local / 'YinYueXiaoTou'
    old = local / 'ShiPu'
    if not preferred.exists() and ((old / 'output').is_dir() or
                                   (old / 'preferences/desktop.json').is_file()):
        return old
    return preferred


def main():
    if not os.environ.get('PIANOSCORE_DATA'):
        os.environ['PIANOSCORE_DATA'] = str(data_dir(Path(os.environ['LOCALAPPDATA'])))
    os.environ['PYTHONNOUSERSITE'] = '1'
    for k in ('QT_PLUGIN_PATH', 'QT_QPA_PLATFORM_PLUGIN_PATH', 'QML2_IMPORT_PATH'):
        os.environ.pop(k, None)
    os.chdir(ROOT)
    if os.name == 'nt':
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('YinYueXiaoTou.Piano.Studio')
    sys.argv[0] = str(ROOT / 'app/gui.py')
    runpy.run_path(sys.argv[0], run_name='__main__')


if __name__ == '__main__':
    main()
