"""Open the standalone local settings sheet, with no key in command-line arguments."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from ui.common import setup_app
from ui.api import ApiWindow

if __name__=='__main__':
    app=setup_app()
    w=ApiWindow()
    w.show()
    sys.exit(app.exec())
