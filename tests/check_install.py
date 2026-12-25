"""Offline health check. Does not install, download or transcribe anything."""
from pathlib import Path
from importlib.metadata import version
import sys
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"app"))
from engine import MANIFEST, setup, executable, bundle, load_transkun, NO_WINDOW

def check():
    import torch
    import torchaudio
    from duet import DuET
    from duet.readable import __version__ as readable
    from tkinter import Tcl
    print("Python", sys.version.split()[0], "Tk", Tcl().eval('info patchlevel'))
    print("PyTorch", torch.__version__, "torchaudio", torchaudio.__version__)
    device=setup('auto')
    print("设备", torch.cuda.get_device_name(0) if device=='cuda' else 'CPU')
    for name in ['ffmpeg','musescore','yt_dlp','deno']:
        exe=executable(name)
        args=['--ignore-config','--no-plugin-dirs'] if name=='yt_dlp' else []
        r=subprocess.run([exe,*args,'-version' if name=='ffmpeg' else '--version'],
                         capture_output=True, timeout=35, creationflags=NO_WINDOW, check=True)
        banner=(r.stdout+r.stderr).decode('utf-8','replace').strip().splitlines()
        print(name, next((line for line in banner if MANIFEST[name]['version'] in line), banner[0] if banner else 'OK'))
    net=load_transkun(device)
    print(MANIFEST['transkun']['variant'], version("transkun"), net.fs,"Hz · 校验和及权重结构正常")
    del net
    model=DuET.from_pretrained(bundle('duet'), device=device, local_files_only=True)
    print("DuET",version("duet-score"),model.metadata["format"],"· engraving",readable)
    del model
    from vision.pianolite import load_model
    from vision.calibration import load_keynet
    visual=load_model(device)
    with torch.inference_mode():
        logits=visual(torch.zeros(1,25,1,144,810,device=device))
    assert logits.shape==(1,25,4,88) and visual.last_finger_logits.shape==(1,25,88,11)
    assert 'heatmaps' in [v.name for v in load_keynet().get_outputs()]
    print('PianoLite joint · KeyNet · OpenCV',version('opencv-python-headless'),'音符与手指输出正常')
    print("本地环境检查通过。")
if __name__=='__main__':
    check()
