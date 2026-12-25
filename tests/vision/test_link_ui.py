"""Explicit network smoke-test of the same input field used by the Windows workbench."""
import sys
import time
from pathlib import Path
import tkinter as tk

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'app'))
import pipeline
from desktop import Studio
from fingering.review import read_json


def check(link,work):
    # Keep acceptance media separate from user imports.
    root=tk.Tk()
    root.withdraw()
    try:
        ui=Studio(root,output=work/'results')
        ui.address.set(link)
        ui.import_button.invoke()
        assert ui.busy,ui.status.get()
        until=time.monotonic()+900
        last=''
        while ui.busy:
            root.update()
            if time.monotonic()>until: raise TimeoutError('Import is still active')
            msg=ui.status.get()
            if msg!=last: print(msg,flush=True)
            last=msg
            time.sleep(.08)
        item=ui.selected()
        if item['state']=='failed':
            assert ui.camera['text']=='关联本地视频'
            raise ValueError(item['err'])
        out=item['target']
        run=read_json(out/'run.json')
        assert run['origin']['method']=='download'
        assert run['status']=='complete' and run['vision']['status'] in ('ready','fallback')
        assert (out/'score.pdf').is_file() and (out/'score.mscz').is_file()
        assert (out/'score.musicxml').is_file()
        assert ui.edition.get()==('指法候选' if run['vision'].get('draft') else '原稿')
        assert run['video_removed'] and not Path(run['source']).exists()
        print('Verified',run['origin']['site'],out,run['score']['pdf_pages'],'pages',run['vision']['status'])
    finally:
        root.destroy()


if __name__=='__main__':
    check(sys.argv[1],Path(sys.argv[2]).resolve())
