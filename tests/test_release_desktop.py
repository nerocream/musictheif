"""Smoke tests with fresh, damaged and legacy profiles. No network or audio device."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import time

ROOT=Path(__file__).resolve().parents[1]


def verify(app,song,profile):
    os.environ.update(QT_QPA_PLATFORM='offscreen',PIANOSCORE_DATA=str(profile))
    os.chdir(app)
    sys.path.insert(0,str(app/'app'))
    from product import PRODUCT,VERSION,APP_ID
    from ui.common import setup_app
    from ui.main import Window
    from ui.chrome import about,privacy
    from ui.jobs import local_engine
    from ui.library import projects
    from engine import DATA,ROOT as target
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QMessageBox
    from PySide6.QtGui import QAction
    from report_privacy import redacted
    assert target==app and DATA==profile
    assert Path(sys.executable).resolve()==local_engine().resolve()==app/'runtime/python.exe'
    assert all(Path(p).is_relative_to(app) for p in sys.path if p)
    guard=AssertionError('An unexpected external request or credential lookup occurred')
    errors=[]
    def failed(ty,ex,tb):
        errors.append(redacted(str(ex)))
    sys.excepthook=failed
    cfg=profile/'preferences/desktop.json'
    api=cfg.with_name('responses.json')
    with patch('credentials.read_key',side_effect=guard),patch('credentials.has_key',side_effect=guard), \
            patch('socket.socket.connect',side_effect=guard),patch('pianoplayer.Piano.connect',lambda self:None):
        qt=setup_app()
        assert qt.applicationName()==PRODUCT and qt.applicationVersion()==VERSION
        assert qt.organizationName()==APP_ID and not qt.windowIcon().isNull()
        def settle():
            for _ in range(10):
                qt.processEvents()
                if errors:raise AssertionError(errors[0])
                time.sleep(.01)
        def check():
            w=Window()
            w.show()
            settle()
            assert w.windowTitle()==PRODUCT
            assert not w.api_page.enabled.isChecked() and not w.api_page.endpoint.text()
            assert not w.api_page.models.currentText() and not w.api_page.key.text()
            actions=[x.text() for x in w.findChildren(QAction)]
            assert '关于'+PRODUCT in actions and '数据与隐私' in actions
            with patch.object(QMessageBox,'about') as dialog:
                about(w)
                assert dialog.call_args.args[1]=='关于'+PRODUCT and VERSION in dialog.call_args.args[2]
            with patch.object(QMessageBox,'information') as dialog:
                privacy(w)
                assert '凭据管理器' in dialog.call_args.args[2]
            return w
        w=check()
        assert not projects(w) and not w.jobs.tasks
        w.close()
        settle()
        assert not api.exists()
        print('PASS empty first run, branding, notices, no implicit cloud settings',flush=True)

        cfg.parent.mkdir(exist_ok=True,parents=True)
        cfg.write_text('{"output": [], "vision": false, "imports": [false, null], "cloud_music":"false"}',encoding='utf8')
        api.write_text('{"enabled":"yes"}',encoding='utf8')
        w=check()
        assert not w.prefs.get('cloud_music',False)
        assert w.jobs.output==profile/'output'
        w.close()
        settle()
        print('PASS malformed settings use local safe defaults',flush=True)

        api.unlink()
        dest=profile/'已有任务 旧版'/'本地练习'/song.name
        shutil.copytree(song,dest)
        def fingerprints():
            return {f.name:hashlib.sha256(f.read_bytes()).hexdigest()
                    for f in [dest/'score.musicxml',dest/'score.pdf',dest/'run.json']}
        before=fingerprints()
        prefs=dict(theme='dark',output=str(dest.parent.parent),imports=[str(dest)],
                   device='cpu',vision=False,waterfall=False,sheet=False)
        cfg.write_text(json.dumps(prefs,ensure_ascii=False),encoding='utf-8-sig')
        w=check()
        assert w.theme=='dark' and w.jobs.output==dest.parent.parent
        assert not w.prefs['vision'] and not w.prefs['waterfall'] and not w.prefs['sheet']
        assert [f for f,m in projects(w)]==[dest]
        w.open_score(dest)
        settle()
        assert w.windowTitle().endswith(' — '+PRODUCT) and w.detail.folder==dest
        w.home()
        settle()
        assert w.windowTitle()==PRODUCT
        w.close()
        settle()
        assert QThreadPool.globalInstance().waitForDone(5000)
        assert before==fingerprints() and not api.exists()
        print('PASS saved library, deduplication, theme and options, title, no modified original')


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--app',type=Path,required=True)
    parser.add_argument('--song',type=Path,required=True)
    args=parser.parse_args()
    with TemporaryDirectory(dir=ROOT/'.build',prefix='desktop - ') as tmp:
        verify(args.app.resolve(),args.song.resolve(),Path(tmp))
