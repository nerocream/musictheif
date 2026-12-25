"""Compare a score played through the app or MuseScore with the local recording."""
from dataclasses import dataclass
from functools import lru_cache
import subprocess

import numpy as np
from scipy.ndimage import gaussian_filter1d,median_filter

from engine import executable,NO_WINDOW

RATE=16000
HOP=160
FPS=RATE//HOP
WINDOW=1536
FFT=4096


def mono(source):
    p=subprocess.run([executable('ffmpeg'),'-v','error','-nostdin','-threads','2',
                      '-protocol_whitelist','file','-i',source,'-map','0:a:0','-vn',
                      '-ac','1','-ar',str(RATE),'-f','f32le','pipe:1'],
                     capture_output=True,creationflags=NO_WINDOW,timeout=360)
    if p.returncode or len(p.stdout)<4*RATE:
        raise ValueError('对照音轨为空或太短。')
    data=np.frombuffer(p.stdout,dtype='<f4')
    if not np.isfinite(data).all() or np.max(np.abs(data))<1e-6:
        raise ValueError('音轨没有足够的有效声音。')
    return data


@lru_cache(maxsize=1)
def _filters():
    from scipy.sparse import csr_matrix
    hz=np.arange(FFT//2+1)*RATE/FFT
    fundamental=440*2**((np.arange(21,109)-69)/12)
    half=np.maximum(RATE/FFT*1.8,fundamental*.053)
    weights=np.maximum(0,1-np.abs(hz[None,:]-fundamental[:,None])/half[:,None])
    weights/=weights.sum(axis=1,keepdims=True)
    return csr_matrix(weights.astype(np.float32))


@dataclass
class Features:
    pitch: np.ndarray
    attacks: np.ndarray
    loudness: np.ndarray
    spectrum: np.ndarray | None=None

    @classmethod
    def read(cls,source):
        return cls.analyze(mono(source))

    @classmethod
    def from_player(cls,line):
        """Measure the actual app timeline without opening an audio output.

        MuseScore's WAV export can ignore per-note playback events even when
        its MIDI export honors them. Read the printed edition through the same
        pedal, roll, glissando and release handling used by the user.
        """
        import ctypes as c
        from pianoplayer import Piano,play_frame
        from scipy.signal import resample_poly
        if not np.isfinite(line.duration) or line.duration<=0:
            raise ValueError('无法核对谱面时长。')
        piano=Piano()
        try:
            ptr,num=c.c_void_p,c.c_int
            write=piano.lib.fluid_synth_write_float
            write.argtypes=[ptr,num,ptr,num,num,ptr,num,num]
            write.restype=num
            # Keep the player's normal 48 kHz rate. Downsample in blocks,
            # including the FIR history and lookahead on either side.
            data=np.empty(round((line.duration+1)*RATE),np.float32)
            block=np.empty((3*RATE,2),np.float32)
            edge=60
            mono=np.zeros(3*RATE+edge*2,np.float32)
            pos=0
            playing=set()
            pedal=False
            frames=iter(zip(line.times,line.frames))
            at,frame=next(frames,(float('inf'),None))
            used=edge
            for i in range(0,len(data),RATE):
                length=min(RATE,len(data)-i)
                limit=3*(i+length)+edge
                while pos<limit:
                    if frame is not None and round(at*48000)<=pos:
                        playing,pedal=play_frame(piano,playing,pedal,frame)
                        at,frame=next(frames,(float('inf'),None))
                        continue
                    count=min(limit-pos,len(block))
                    if frame is not None:count=min(count,round(at*48000)-pos)
                    buffer=block.ctypes.data
                    if write(piano.synth,count,buffer,0,2,buffer,1,2)!=0:
                        raise OSError('钢琴回放取样失败。')
                    np.add(block[:count,0],block[:count,1],out=mono[used:used+count])
                    used+=count
                    pos+=count
                data[i:i+length]=resample_poly(mono[:used],1,3)[edge//3:edge//3+length]
                mono[:2*edge]=mono[used-2*edge:used]
                used=2*edge
        finally:
            piano.close()
        data*=.5
        if not np.isfinite(data).all() or np.max(abs(data))<1e-6:
            raise ValueError('钢琴回放没有可对照的声音。')
        return cls.analyze(data)

    @classmethod
    def analyze(cls,audio):
        from scipy.fft import rfft
        signal=np.asarray(audio,dtype=np.float32)
        count=len(signal)//HOP+1
        if count<3:raise ValueError('音轨没有足够的有效声音。')
        matrix=_filters()
        win=np.hanning(WINDOW).astype(np.float32)
        raw=np.empty((count,88),np.float32)
        rms=np.empty(count,np.float32)
        for i in range(0,count,512):
            # Pad only the first and final FFT windows. Avoid another full
            # recording-sized copy for every concurrent comparison.
            a=i*HOP-WINDOW//2
            b=(min(i+512,count)-1)*HOP+WINDOW//2
            chunk=signal[max(0,a):b]
            if a<0 or b>len(signal):
                chunk=np.pad(chunk,(max(0,-a),max(0,b-len(signal))))
            f=np.lib.stride_tricks.sliding_window_view(chunk,WINDOW)[::HOP]
            spec=np.abs(rfft(f*win,n=FFT,axis=1,workers=2))
            raw[i:i+len(f)]=(matrix@spec.T).T
            rms[i:i+len(f)]=np.sqrt(np.mean(f*f,axis=1))
        del spec,f,chunk
        level=max(float(np.quantile(rms,.93)),.000001)
        loudness=np.clip(rms/level,0.,2.)
        # Estimate a gentle recording-specific spectral envelope. Per-frame
        # normalization prevents global gain from masquerading as a pitch error.
        raw/=level
        envelope=gaussian_filter1d(np.quantile(raw,.92,axis=0),5)
        reference=np.maximum(envelope,float(np.max(envelope))*.09+1e-6)
        raw/=reference.astype(np.float32)[None,:]
        np.log1p(raw,out=raw)
        flux=np.empty(count-2,np.float32)
        for i in range(0,count,1024):
            # Compute flux before normalizing. Its two-frame lookahead still
            # points to the next unmodified block.
            end=min(count-2,i+1024)
            if i<end:
                flux[i:end]=np.maximum(0,raw[i+2:end+2]-raw[i:end]).sum(axis=1)
            block=raw[i:i+1024]
            norm=np.sqrt((block*block).sum(axis=1,keepdims=True))
            block/=np.maximum(.2,norm)
        flux=gaussian_filter1d(np.pad(flux,(1,1)),1.25)
        attacks=np.clip(flux/max(.001,float(np.quantile(flux,.96))),0,2)
        return cls(raw,attacks,loudness)


def _corr(x,y):
    x,y=x-x.mean(),y-y.mean()
    return float(x@y/max(1.e-8,float(np.linalg.norm(x)*np.linalg.norm(y))))


def _lag(x,y,start,stop,expected,radius):
    # Position always means rendered time. A positive lag indexes later source audio.
    a=max(start,0,radius-expected)
    b=min(stop,len(y),len(x)-expected-radius)
    if b-a<65:
        return expected,0.
    yy=y[a:b]
    xx=x[a+expected-radius:b+expected+radius]
    centered=yy-yy.mean()
    if np.linalg.norm(centered)<1.e-5:return expected,0.
    scores=np.correlate(xx,centered,mode='valid')
    # Normalized cross-correlation: a louder adjacent passage must not
    # displace a quieter matching passage.
    n=len(yy)
    sums=np.r_[0.,np.cumsum(xx,dtype=float)]
    energy=np.r_[0.,np.cumsum(xx*xx,dtype=float)]
    var=energy[n:]-energy[:-n]-(sums[n:]-sums[:-n])**2/n
    scores=scores/np.sqrt(np.maximum(var,1.e-8))
    peak=int(np.argmax(scores))
    return expected+peak-radius,_corr(xx[peak:peak+len(yy)],yy)


@dataclass
class Alignment:
    rendered: np.ndarray
    original: np.ndarray
    lag_s: float
    strength: float
    renderer: str='musescore'

    @classmethod
    def estimate(cls,ref,synth,origin,duration):
        x,y=ref.attacks,synth.attacks
        size=min(len(y),max(1,round(duration*FPS)))
        estimate=round(origin*FPS)
        radius=min(68,max(5,size//6))
        lag,strength=_lag(x,y,0,min(size,5400),estimate,radius)
        # An introduction or a long rest may have no reliable attack.
        # Require consistent offsets across independent parts of a long take.
        if size>5400:
            blocks=min(9,size//1500)
            edges=np.linspace(0,size,blocks+1,dtype=int)
            votes=[]
            for a,b in zip(edges,edges[1:]):
                dt,r=_lag(x,y,int(a),int(min(a+3600,b)),estimate,radius)
                if r>=.18 and abs(dt-estimate)<=.36*FPS:votes.append((dt,r))
            if votes:
                groups=[[v for v in votes if abs(v[0]-center)<=5] for center,_ in votes]
                best=max(groups,key=lambda g:(len(g),sum(v for _,v in g)))
                if len(best)>=2 or (len(votes)==1 and strength<.1 and best[0][1]>.40):
                    lag=round(float(np.median([dt for dt,r in best])))
                    strength=float(np.median([r for dt,r in best]))
        if strength<.1 or abs(lag-estimate)>.36*FPS:
            raise ValueError('回放与原录音的起音无法可靠对齐，已保留原谱。')
        # Freeze this map for every candidate. Local alignment must not hide an edit.
        centers=np.arange(0,size,300)
        local=[]
        for i in centers:
            dt,r=_lag(x,y,max(0,i-320),min(size,i+320),lag,14)
            local.append(dt if r>.2 else lag)
        local=median_filter(np.asarray(local,dtype=float),3,mode='nearest')
        rendered=np.arange(size)
        target=rendered+np.rint(np.interp(rendered,centers,local)).astype(int)
        mask=(target>=0)&(target<len(x))
        if mask.sum()<max(90,.78*size):
            raise ValueError('原录音与乐谱的有效重合区间太短。')
        rendered,target=rendered[mask],target[mask]
        value=_corr(x[target],y[rendered])
        if value<.13:
            raise ValueError('全曲起音相关性不足，停止自动修改。')
        return cls(rendered,target,lag/FPS,round(value,4))


@dataclass
class Comparison:
    reference: Features
    synth: Features
    sync: Alignment
    pitch: np.ndarray
    onset: np.ndarray
    volume: np.ndarray
    active: np.ndarray
    error: np.ndarray

    @classmethod
    def measure(cls,reference,synth,sync):
        i,j=sync.original,sync.rendered
        if j[-1]>=len(synth.attacks):
            raise ValueError('候选版的回放长度发生了变化。')
        # Cosine error of the local piano spectrum, smoothed attack and relative
        # amplitude. Weights are fixed across the baseline and all proposals.
        dot=np.empty(len(i),np.result_type(reference.pitch,synth.pitch))
        for a in range(0,len(i),2048):
            sl=slice(a,a+2048)
            dot[sl]=np.einsum('ij,ij->i',reference.pitch[i[sl]],synth.pitch[j[sl]])
        pitch=np.clip(1-dot,0,1)
        onset=abs(reference.attacks[i]-synth.attacks[j])
        volume=abs(reference.loudness[i]-synth.loudness[j])
        active=reference.loudness[i]>.038
        if not active.any():
            raise ValueError('原录音有效信息不足。')
        # The angle of two zero spectra is undefined. Silence must incur
        # zero pitch loss, while a sounding tail in a rest remains audible.
        pitch[~active]=0.
        error=.68*pitch+.22*onset+.10*volume
        error[~active]=.55*volume[~active]+.45*onset[~active]
        return cls(reference,synth,sync,pitch,onset,volume,active,error)

    def region(self,start,end):
        a,b=np.searchsorted(self.sync.original,[start*FPS,end*FPS])
        return slice(int(a),int(b))

    def stats(self):
        m=self.active
        # A release can change only the tail in a rest. Measure that too,
        # while guarding audible notes and quiet sections independently.
        data={k:round(float(np.mean(getattr(self,k)[m])),7)
              for k in ('pitch','onset','volume')}
        data['error']=round(float(np.mean(self.error)),7)
        data['active_error']=round(float(np.mean(self.error[m])),7)
        data['quiet']=round(float(np.mean(self.error[~m])),7) if not m.all() else 0.
        return data

    def local(self,start,end):
        sl=self.region(start,end)
        return float(self.error[sl].mean()) if sl.stop>sl.start else 0.

    def spectral_gap(self,start,end,midi):
        sl=self.region(start,end)
        if sl.stop-sl.start<3 or not 21<=midi<=108:
            return 0.
        bins=[midi-21+k for k in (0,12,19) if midi+k<=108]
        src=self.reference.pitch[self.sync.original[sl]][:,bins]
        dst=self.synth.pitch[self.sync.rendered[sl]][:,bins]
        return float(np.mean(dst-src,axis=0)@np.asarray([1.,.45,.2])[:len(bins)])
