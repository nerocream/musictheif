"""Local, short audition of the edited notation, independent of the performance."""
from io import BytesIO
import wave


def events(score, bar, only=None):
    """Freeze note values on the GUI thread before the sound job starts."""
    ctx = score.contexts[bar]
    result = []
    for n in score.by_bar[bar]:
        if n.rest or not n.length or (only is not None and n.uid!=only):
            continue
        if only is None and n.tied_in and n.start>0:
            continue
        start = ctx.elapsed(n.start)
        duration = ctx.elapsed(n.start+n.length)-start
        if only is None and n.tied_out:
            for item in score._linked(n):
                if item.start>n.start and item.bar==n.bar:
                    duration += ctx.elapsed(item.start+item.length)-ctx.elapsed(item.start)
        result.append((start if only is None else 0., min(duration,4.),n.midi))
    return result


def sound_bytes(notes):
    import numpy as np
    if not notes:
        raise ValueError('这个小节没有可试听的音符。')
    rate = 44100
    total = min(15.,max(n[0]+n[1] for n in notes)+.27)
    y = np.zeros(int(rate*total),dtype=np.float64)
    for start,duration,midi,*parameters in notes:
        volume = min(1.5,max(.1,parameters[0]/76)) if parameters else 1.
        offset = int(start*rate)
        length = min(len(y)-offset,int((duration+.24)*rate))
        if length<=0:
            continue
        t = np.arange(length)/rate
        freq = 440*2**((midi-69)/12.)
        phase = 2*np.pi*freq*t
        tone = (np.sin(phase)+.33*np.sin(2.0006*phase)*np.exp(-2*t)
                +.17*np.sin(3.002*phase)*np.exp(-4*t)+.08*np.sin(4.004*phase)*np.exp(-7*t))
        env = (1-np.exp(-t*350))*np.exp(-t*(1.15+freq/1750))
        env *= np.exp(-np.maximum(0,t-duration)*22)
        y[offset:offset+length] += tone*env*volume
    fade = min(len(y),int(rate*.025))
    y[-fade:] *= np.linspace(1,0,fade)
    y = np.tanh(y*.34)
    out = BytesIO()
    with wave.open(out,'wb') as f:
        f.setparams((1,2,rate,0,'NONE','not compressed'))
        f.writeframes((y*21500).astype('<i2').tobytes())
    return out.getvalue()


def play(notes):
    import winsound
    winsound.PlaySound(sound_bytes(notes),winsound.SND_MEMORY|winsound.SND_NODEFAULT)
