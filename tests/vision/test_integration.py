"""Headless Windows UI test. Local files, no platform connections, no simulated inference."""
from pathlib import Path
import sys
import time
import tkinter as tk
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'app'))
sys.path.insert(1,str(Path(__file__).resolve().parent))
import pipeline
from desktop import Studio
from engine import fingerprint
from vision.dialog import Setup
from fingering.dialog import Review
from fingering.review import read_json,load
from verify_results import round_trip


def run(work):
    work.mkdir(parents=True,exist_ok=False)
    root=tk.Tk()
    root.withdraw()
    def wait(ok,seconds=200):
        until=time.monotonic()+seconds
        while not ok():
            root.update()
            time.sleep(.025)
            if time.monotonic()>until:
                raise TimeoutError('UI not responding')
    try:
        ui=Studio(root,output=work/'scores')
        ui.add([ROOT/'tests/vision/samples/2024-09-02_14-10-41.mp4'])
        root.update()
        job=ui.selected()
        video=job['src']
        camera=Setup(root,job)
        camera.win.withdraw()
        camera.auto()
        assert len(camera.points)==4, camera.status.get()
        camera.undo()
        assert len(camera.points)==3
        camera.reset()
        cal=read_json(video.with_suffix('.json'))
        for x,y in cal['corners']:
            e=type('Click',(),dict(x=camera.ox+x*camera.scale,y=camera.oy+y*camera.scale))
            camera.click(e)
        camera.accept('manual')
        assert camera.result['calibration']['corners']==cal['corners']
        print('Manual calibration + KeyNet OK')
        # A rights holder can explicitly associate a local copy with a URL.
        # This deliberately synthetic ID is never sent to any website.
        url='https://www.bilibili.com/video/BV1Test00002/?p=1'
        with patch('pipeline.download',side_effect=AssertionError('unexpected network access')) as fetch:
            ui.add([url])
            root.update()
            assert ui.selected()['link']
            with patch('desktop.filedialog.askopenfilename',return_value=str(video)):
                ui.config_video()
            wait(lambda:not ui.busy)
            item=ui.selected()
            assert item['state']=='done',item
            assert job['state']=='pending'
            out=item['target']
            result=read_json(out/'run.json')
            assert result['origin']['method']=='local'
            assert result['vision']['status']=='ready',result['vision']
            assert ui.review_button['state']=='normal'
            assert ui.edition.get()=='指法候选'
            with patch('desktop.os.startfile') as open_file:
                ui.open('pdf')
                open_file.assert_called_once_with(out/'fingering_draft.pdf')
            fetch.assert_not_called()
            assert result['origin']['site']=='B站' and result['origin']['url']==url
            assert Path(result['source'])==video and result['origin']['sha256']==fingerprint(video)
            print('Explicit local association and queue isolation OK')
        before={p:fingerprint(p) for p in out.glob('score.*')}
        before[out/'performance.mid']=fingerprint(out/'performance.mid')
        rev=Review(root,out,on_midi=lambda p:ui.add([p]))
        rev.win.withdraw()
        wait(lambda:rev.row and not rev.active and rev.waiting is None)
        rev.filter.set('待确认候选')
        rev.fill()
        root.update()
        assert len(rev.items)==result['vision']['candidates']
        rev.accept()
        root.update()
        rev.confirm('L3')
        root.update()
        rev.confirm('')
        root.update()
        assert len(rev.edits['labels'])==3,rev.edits
        rev.step(1)
        wait(lambda:not rev.active and rev.waiting is None)
        rev.export()
        wait(lambda:not rev.exporting)
        assert rev.opened and round_trip(rev.opened/'fingering.mscz')==2,rev.notice.get()
        ui.refresh()
        assert ui.edition.get()=='确认版'
        with patch('desktop.os.startfile') as open_file:
            ui.open('pdf')
            open_file.assert_called_once_with(rev.opened/'fingering.pdf')
        rev.mode.set('改音')
        rev.fill()
        root.update()
        # This clip may have no extra audio notes after stricter pitch checks.
        # Exercise a real addition or deletion and verify its direction.
        delta={'audio_only':-1,'visual_only':1}
        i=next(i for i,e in rev.items.items() if e['kind'] in delta)
        change=delta[rev.items[i]['kind']]
        rev.goto(i)
        root.update()
        rev.toggle()
        rev.midi()
        wait(lambda:not rev.exporting)
        assert ui.selected()['src'].name=='performance_assisted.mid',rev.notice.get()
        assisted=ui.selected()['src']
        assert pipeline.midi_stats(assisted)['note_ons']==result['performance']['note_ons']+change
        assert pipeline.midi_stats(assisted)['cc64_events']==result['performance']['cc64_events']
        rev.close()
        report,edits=load(out)
        assert len(edits['labels'])==3 and edits['changes']==[i]
        assert all(fingerprint(p)==h for p,h in before.items())
        print('Preview, edits, saved decisions, MSCZ round-trip, MIDI and untouched original OK')
        ui.begin(only=ui.tree.selection()[0])
        wait(lambda:not ui.busy)
        assert ui.selected()['state']=='done',ui.selected()
        assert (ui.selected()['target']/'performance.mid').read_bytes()==assisted.read_bytes()
        print('User-approved MIDI -> DuET -> score OK')
    finally:
        root.destroy()


if __name__=='__main__':
    run(Path(sys.argv[1]).resolve())
