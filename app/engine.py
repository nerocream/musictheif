"""Pinned local inference, audio transcription and score generation."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import wave
from compute import audio_threads,memory_tight,threads

ROOT = Path(__file__).resolve().parents[1]
# The installed application stores projects outside the read-only program tree.
DATA = Path(os.environ.get('PIANOSCORE_DATA') or ROOT).resolve()
MANIFEST = json.loads((ROOT/'config/components.json').read_text(encoding='utf8'))
os.environ.update(HF_HUB_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
# Per-process defaults, applied before NumPy/SciPy and torch are imported.
# Small BLAS calls do not need a pool per core or busy-waiting between stages.
os.environ.setdefault('OPENBLAS_NUM_THREADS','1')
os.environ.setdefault('KMP_BLOCKTIME','0')
os.environ["PATH"] = str(ROOT / "tools") + os.pathsep + os.environ["PATH"]
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)

def publish_file(temp,path):
    """Commit a finished local file even while another window briefly reads its old version."""
    import time
    for wait in (.015,.035,.075,.15,.30,None):
        try:
            os.replace(temp,path)
            return
        except PermissionError as exc:
            if wait is None or getattr(exc,'winerror',None) not in (5,32,33):
                raise
            time.sleep(wait)


def fingerprint(path):
    with path.open('rb') as fp:
        return hashlib.file_digest(fp, 'sha256').hexdigest()

def checked(path, expected):
    if not path.is_file():
        raise FileNotFoundError(f"缺少文件 {path}")
    if fingerprint(path) != expected:
        raise ValueError(f"文件校验失败，已停止加载 {path}")
    return path

def executable(name):
    entry = MANIFEST[name]
    return checked(ROOT/entry['path'], entry['sha256'])

def bundle(name):
    entry = MANIFEST[name]
    directory = ROOT/entry['directory']
    for file, sha in entry['files'].items():
        checked(directory/file, sha)
    return directory

def setup(device):
    import torch
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    if device == 'auto':
        device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == 'cuda' and not torch.cuda.is_available():
        raise RuntimeError("CUDA 不可用。可选择 CPU 运行。")
    torch.set_num_threads(threads(device))
    return device

def read_weights(path):
    """Load an already verified, pinned torch archive without a full extra copy."""
    import torch
    try:
        return torch.load(path,map_location='cpu',weights_only=True,mmap=True)
    except (OSError,RuntimeError,TypeError):
        # Some file systems cannot map an otherwise valid checkpoint.
        return torch.load(path,map_location='cpu',weights_only=True)


def load_transkun(device):
    from transkun.ModelTransformer import Config, TransKun
    if importlib.metadata.version('transkun') != MANIFEST['transkun']['package']:
        raise RuntimeError('Transkun 版本不匹配，需使用 2.0.1。')
    directory = bundle('transkun')
    settings = json.loads((directory / '2.0.conf').read_text(encoding='utf8'))['Model']
    assert settings['module'] == 'transkun.ModelTransformer'
    config = Config()
    for key, value in settings['config'].items():
        setattr(config, key, value)
    net = TransKun(conf=config)
    weights = read_weights(directory / '2.0.pt')
    state = weights.get('best_state_dict', weights.get('state_dict'))
    net.load_state_dict(state, strict=True, assign=True)
    return net.eval().to(device)

def decode(source, path, rate):
    args = [executable("ffmpeg"), "-nostdin", "-v", "error", "-protocol_whitelist", "file",
            "-i", source, "-map", "0:a:0", "-vn", "-ac", "2", "-ar", str(rate),
            "-c:a", "pcm_s16le", path]
    p = subprocess.run(args, capture_output=True, creationflags=NO_WINDOW)
    if p.returncode:
        detail = p.stderr.decode("utf8", "replace").strip()[-700:]
        raise RuntimeError(f"无法读取音轨。请确认文件含有可播放的音频。\n{detail}")

def read_stereo(reader,block_frames=65536):
    """Convert decoded s16le to float32 without a second recording in RAM."""
    import numpy as np
    size=reader.getnframes()
    if size<=0:raise ValueError('音频内容为空。')
    if reader.getnchannels()!=2 or reader.getsampwidth()!=2 or reader.getframerate()<=0:
        raise ValueError('解码后的音轨格式不符合预期。')
    if block_frames<=0:raise ValueError('无效的读取长度。')
    result=np.empty((size,2),dtype=np.float32)
    for start in range(0,size,block_frames):
        count=min(block_frames,size-start)
        raw=reader.readframes(count)
        if len(raw)!=count*4:raise ValueError('音频数据不完整，请检查源文件。')
        frames=np.frombuffer(raw,dtype='<i2').reshape(count,2)
        np.multiply(frames,np.float32(1./32768),out=result[start:start+count])
    return result


def transcribe_media(source, output, device, emit, *, compare=True, metrics=None):
    import torch
    from transkun.Data import writeMidi
    net = load_transkun(device)
    with TemporaryDirectory(prefix="pcm-", dir=os.environ.get('SHIPU_JOB_TEMP') or output.parent) as temp:
        wavepath = Path(temp) / 'decoded.wav'
        decode(source, wavepath, net.fs)
        with wave.open(str(wavepath), 'rb') as f:
            samples=read_stereo(f)
            seconds=len(samples)/f.getframerate()
            tensor = torch.from_numpy(samples).to(device)
            del samples
    emit(f'分析 {seconds:.1f} 秒钢琴演奏，识别按键和延音踏板…')
    from concurrent.futures import ThreadPoolExecutor
    from music.intervals import accelerated
    with audio_threads(device), accelerated(net,metrics), ThreadPoolExecutor(1,thread_name_prefix='audio-check') as pool:
        pending=None
        if compare and not memory_tight() and (device=='cuda' or (os.cpu_count() or 1)>=8):
            def listen():
                from fusion.audio import Independent
                with torch.inference_mode():
                    return Independent(tensor,net.fs)
            pending=pool.submit(listen)
        with torch.inference_mode():
            events = net.transcribe(tensor, discardSecondHalf=False)
        if not any(ev.pitch > 0 for ev in events):
            raise ValueError('没有识别到钢琴音符，请检查音频或视频的第一条音轨。')
        with output.open('xb') as f:
            writeMidi(events).write(f)
        if compare:
            try:
                from fusion.audio import audit
                with torch.inference_mode():
                    audit(net, tensor, events, output.parent/'audio', emit, pending=pending)
            except Exception as exc:
                from report_privacy import error_report
                (output.parent/'comparison-error.log').write_text(error_report(), encoding='utf8')
                emit(f'辅助复核未完成，保留 Transkun 原始演奏。{type(exc).__name__}')
    return round(seconds, 3)

def compose(midi, outdir, title, device, emit):
    import torch
    from music.duet_weights import load_model
    if device == 'cuda':
        torch.cuda.empty_cache()
    model = load_model(device)
    def progress(w):
        emit(f"已处理第 {w['index']+1} 段，新增 {w['new_notes']} 个音符。")
    runner=None
    if device=='cpu' or (device=='cuda' and hasattr(torch.cuda,'CUDAGraph')):
        try:
            from music.decoder import Runner
            runner=Runner(model.model)
            model.model.generate_rows=runner
        except (RuntimeError,ValueError,ImportError,AttributeError,TypeError,IndexError):
            runner=None
    try:
        report=model.transcribe(midi, outdir, title=title, progress=progress)
        if runner is not None:
            report['decoder']=runner.stats
            if runner.stats.get('fallback') or runner.stats['mismatches']:
                emit('部分片段已由 DuET 原始解码重新核验。')
        return report
    finally:
        if runner is not None:
            del model.model.generate_rows
