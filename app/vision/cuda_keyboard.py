"""CUDA implementation of the fixed PianoVid-R keyboard view.

Keep the original OpenCV map. For each 800 x 144 pixel integrate the exact
4.5 x 4.5 box of quantized cubic samples in the 3600 x 648 intermediate.
The axis weights are permutations of [2,2,2,2,1]/9. The two-dimensional
denominator 81 is odd, so no rounded pixel is a half-way tie. Do not use
this shortcut for a different frame size, color space or interpolation.
"""
import ctypes as c
from functools import lru_cache

import cv2
import numpy as np
import torch

from native_cuda import Kernel

SOURCE=br"""
__device__ __forceinline__ int bound(int coordinate, int length) {
    return min(max(coordinate,0),length-1);
}
__device__ __forceinline__ int sample(const unsigned char *frame,
    int width,int height,int zero,int x,int y,const short *kernel) {
    int accum=16384;
    const bool inside=(x>0 && y>0 && x<width-2 && y<height-2);
    #pragma unroll
    for (int v=0;v<4;v++) {
        int r=y+v-1;
        #pragma unroll
        for (int u=0;u<4;u++) {
            int col=x+u-1;
            int val=0;
            if (inside) val=frame[r*width+col];
            else if (!zero || ((unsigned)r < (unsigned)height && (unsigned)col < (unsigned)width))
                val=frame[bound(r,height)*width+bound(col,width)];
            accum+=kernel[v*4+u]*val;
        }
    }
    return min(255,max(0,accum>>15));
}
extern "C" __global__ void keyboard(const unsigned char *frame,const short2 *coord,
    const unsigned short *frac,const short *taps,unsigned char *out,
    int width,int height,int zero) {
    int i=blockIdx.x*blockDim.x+threadIdx.x;
    if (i>=800*144) return;
    int x=i%800, y=i/800;
    int offset=(9*y/2)*3600 + (9*x/2);
    int total=0;
    #pragma unroll 1
    for (int row=0;row<5;row++) {
        int sum=0;
        #pragma unroll 1
        for (int col=0;col<5;col++) {
            int j=offset+3600*row+col;
            short2 p=coord[j];
            int value=sample(frame,width,height,zero,p.x,p.y,taps+16*(frac[j]&1023));
            sum+=value*(col==((x&1)?0:4)?1:2);
        }
        total+=sum*(row==((y&1)?0:4)?1:2);
    }
    out[i]=(total+40)/81;
}
"""


@lru_cache(1)
def coefficients():
    # Query the installed OpenCV for the response at every fractional phase.
    # It quantizes cubic weights to Q15 for uint8 and fixes rounding residue
    # by adjusting one tap of the lower-right quadrant.
    origin=np.full((32,32,2),2,np.int16)
    phase=np.arange(1024,dtype=np.uint16).reshape(32,32)
    impulses=np.zeros((16,6,6),np.float32)
    ids=np.arange(16)
    impulses[ids,1+ids//4,1+ids%4]=1
    taps=np.stack([cv2.remap(a,origin,phase,cv2.INTER_CUBIC) for a in impulses],-1)
    weights=np.rint(taps.reshape(1024,16)*32768).clip(-32768,32767).astype(np.int32)
    residue=32768-weights.sum(axis=1)
    corners=np.array([10,11,14,15])
    square=weights[:,corners]
    choice=np.where(residue>0,square.argmax(1),square.argmin(1))
    weights[np.arange(1024),corners[choice]]+=residue.astype(np.int32)
    if weights.min() < -32768 or weights.max()>32767:
        raise ValueError('unsupported interpolation coefficients')
    return np.ascontiguousarray(weights,dtype=np.int16)


class Projector:
    """Single producer per camera, bounded pinned buffers and a private CUDA stream."""
    def __init__(self,rect):
        width,height=rect.size
        xy,indices=rect.maps
        if (width < 1 or height < 1 or width*height>4096*2160 or
                xy.shape!=(648,3600,2) or xy.dtype!=np.int16 or
                indices.shape!=(648,3600) or indices.dtype!=np.uint16 or
                not xy.flags.c_contiguous or not indices.flags.c_contiguous):
            raise ValueError('Unsupported keyboard map')
        dev=torch.device('cuda',torch.cuda.current_device())
        if torch.cuda.mem_get_info(dev)[0] < 256 << 20:
            raise RuntimeError('Limited GPU memory')
        self.rect=rect
        self.stream=torch.cuda.Stream(device=dev)
        self.event=torch.cuda.Event(blocking=True)
        with torch.cuda.stream(self.stream):
            self.inp=torch.empty((height,width),dtype=torch.uint8,device=dev)
            self.out=torch.empty((144,800),dtype=torch.uint8,device=dev)
            self.upload=torch.empty_like(self.inp,device='cpu',pin_memory=True)
            self.raw=self.upload.numpy()
            self.download=torch.empty_like(self.out,device='cpu',pin_memory=True)
            self.buffer=self.download.numpy()
            # Keep all tensors and kernel arguments alive until the stream finishes.
            self.arrays=(self.inp,torch.from_numpy(xy).to(dev),
                         torch.from_numpy(indices.view(np.int16)).to(dev),
                         torch.from_numpy(coefficients()).to(dev),self.out)
        ptr=c.c_void_p
        self.args=[ptr(t.data_ptr()) for t in self.arrays]
        self.args.extend(c.c_int(u) for u in (width,height,int(bool(rect.bounds))))
        self.params=(ptr*len(self.args))(*(c.addressof(v) for v in self.args))
        self.module=Kernel(dev,SOURCE,b'keyboard')
        try:
            # A black intro is a weak test. Probe all gray levels independently.
            probe=np.random.default_rng(301).integers(0,256,self.raw.shape,dtype=np.uint8)
            if not np.array_equal(self(probe),rect(probe)):
                raise ValueError('OpenCV keyboard projection differs')
        except BaseException:
            self.close()
            raise

    def __call__(self,frame):
        if frame.shape!=self.raw.shape or frame.dtype!=np.uint8:
            raise ValueError('Unsupported keyboard frame')
        np.copyto(self.raw,frame)
        with torch.cuda.stream(self.stream):
            self.inp.copy_(self.upload,non_blocking=True)
            self.module.launch(900,128,self.stream,self.params)
            self.download.copy_(self.out,non_blocking=True)
            self.event.record(self.stream)
            self.event.synchronize()
        # Consumers keep references during overlapping time windows.
        out=self.buffer.copy()
        if self.rect.mask:
            out[:,:self.rect.mask[0]]=0
            out[:,self.rect.mask[1]:]=0
        return out

    def close(self):
        try:
            self.stream.synchronize()
        finally:
            self.module.close()
