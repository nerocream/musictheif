"""Exercise UI queue/actions and actual offline execution without popping up windows."""
import sys
from pathlib import Path
import time
import traceback
import json
from unittest.mock import patch
import os
import tempfile
import tkinter as tk

rootpath=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(rootpath/'app'))
sys.path.insert(1,str(Path(__file__).resolve().parent))
from desktop import Studio
from verify import verify
from engine import MANIFEST, bundle

def main(work):
    root=tk.Tk()
    root.withdraw()
    ui=Studio(root,output=work)
    root.update()
    dim=(root.winfo_reqwidth(),root.winfo_reqheight())
    # Must reject a mismatching No Ext pin, never redirect to a different model.
    with patch.dict(MANIFEST['transkun']['files'],{'2.0.pt':'0'*64}):
        try:
            bundle("transkun")
        except ValueError:
            pass
        else:
            raise AssertionError("unverified model was accepted")
    bad=work/'临时测试.mid'
    bad.write_bytes(b'broken-midi')
    ui.add([bad])
    files=[rootpath/'tests'/('春日小练习'+ext) for ext in ('.mid','.mp4')]
    ui.add(files)
    ui.add(files)
    assert len(ui.jobs)==3
    assert ui.tree.get_children()==tuple(reversed(ui.jobs))
    def drain():
        ui.begin()
        assert ui.busy
        end=time.monotonic()+300
        while ui.busy:
            if time.monotonic() > end:
                raise TimeoutError("queue stalled")
            root.update()
            time.sleep(.03)
    drain()
    rows=list(ui.jobs.values())
    assert [r['state'] for r in rows]==['failed','done','done'],str(rows)
    summaries=[verify(r['target']) for r in rows[1:]]
    # Exercise both Open buttons without opening external windows.
    assert ui.pdf['state']=='normal' and ui.edit['state']=='normal'
    with patch('desktop.os.startfile') as openfile, patch('desktop.launch_editor') as open_editor:
        ui.open('pdf')
        openfile.assert_called_once_with(rows[2]['target']/'score.pdf')
        ui.open('project')
        open_editor.assert_called_once()
        assert open_editor.call_args.args[1].is_file()
        ui.open('folder')
        assert openfile.call_args.args[0]==rows[2]['target']
    bad.write_bytes((rootpath/'tests/春日小练习.mid').read_bytes())
    old=rows[0]['target']
    drain()
    assert len(ui.jobs)==3 and all(r['state']=='done' for r in rows)
    assert rows[0]['target']!=old and (old/'run.json').is_file()
    summaries.append(verify(rows[0]['target']))
    ui.tree.selection_set(list(ui.jobs.keys()))
    ui.drop()
    assert not ui.jobs and rows[-1]['target'].exists() and bad.exists()
    xml=rows[1]['target']/'score.musicxml'
    ui.add([xml])
    drain()
    r=ui.selected()
    assert r['state']=='done',str(r)
    summaries.append(verify(r['target']))
    assert xml.read_bytes()==(r['target']/'score.musicxml').read_bytes()
    root.destroy()
    return dict(status='passed',gui_requested=dim,files=summaries)

if __name__=='__main__':
    where=Path(sys.argv[1]).resolve()
    where.mkdir(parents=True,exist_ok=False)
    try:
        result=main(where)
    except Exception:
        (where/'failure.txt').write_text(traceback.format_exc(),encoding='utf8')
        raise
    (where/'passed.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
