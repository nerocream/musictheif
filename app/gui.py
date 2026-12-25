"""Interactive GUI entry point used by the desktop EXE and the source build."""
import os
import sys
from pathlib import Path
_root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(_root/'app'))
_site=_root/'.venv/Lib/site-packages'
if not (_root/'runtime/python311.dll').is_file() and _site.is_dir() and str(_site) not in sys.path:
    sys.path.insert(1,str(_site))
from report_privacy import error_report
from product import PRODUCT

def failed(ty,value,tb):
    from engine import DATA
    detail=error_report(ty,value,tb)
    try:
        dest=DATA/'logs'
        dest.mkdir(parents=True,exist_ok=True)
        (dest/'desktop-error.log').write_text(detail,encoding='utf8')
    except OSError:
        pass
    if sys.stderr:sys.stderr.write(detail)
    if os.environ.get('QT_QPA_PLATFORM')!='offscreen':
        import ctypes
        ctypes.windll.user32.MessageBoxW(None,'界面出现异常。请查看应用数据目录中的 logs/desktop-error.log。',PRODUCT,16)

def launch():
    sys.excepthook=failed
    testing=sys.argv[1:]==['--self-check']
    if testing:
        os.environ['QT_QPA_PLATFORM']='offscreen'
    from ui.common import setup_app
    from ui.main import Window
    app=setup_app()
    paths=[] if testing or sys.argv[1:]==['--guide'] else sys.argv[1:]
    window=Window(paths)
    window.show()
    if testing:
        from engine import DATA,bundle,executable
        from PySide6.QtCore import QTimer
        check=DATA/'logs'
        check.mkdir(exist_ok=True,parents=True)
        for i in (1,2,3,4,0):
            window.show_page(i)
            app.processEvents()
        assert window.isVisible() and window.homepage.go.isVisible()
        window.homepage.link.setText('example')
        assert not window.homepage.go.isEnabled()
        window.homepage.link.setText('https://www.bilibili.com/video/BV'+'0'*10+'/')
        assert window.homepage.go.isEnabled()
        window.homepage.link.clear()
        for component in ('duet','transkun','pianolite','mediapipe','keynet','pianolite_code','comparison','piano','homr'):
            bundle(component)
        for tool in ('ffmpeg','musescore','yt_dlp','deno'): executable(tool)
        from ui.livescore import System,toolkit
        probe=System(toolkit(),'<score-partwise version="4.0"><part-list><score-part id="P1">'
                     '<part-name>Piano</part-name></score-part></part-list><part id="P1"><measure number="1">'
                     '<attributes><divisions>1</divisions><clef><sign>G</sign><line>2</line></clef></attributes>'
                     '<note id="sp0"><pitch><step>C</step><octave>4</octave></pitch>'
                     '<duration>4</duration><type>whole</type></note></measure></part></score-partwise>')
        assert 0 in probe.hits
        (check/'self-check.txt').write_text('UI, desktop runtime, models and tools OK',encoding='utf8')
        QTimer.singleShot(150,app.quit)
    return app.exec()

if __name__=='__main__':
    raise SystemExit(launch())
