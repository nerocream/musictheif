"""Optional float32 interval search using the existing Windows PyTorch CUDA runtime.

Only the constant kernel below is compiled. Each block works on one of the
independent pitches. Strict comparisons preserve the original first-maximum
tie rule, including a skip and optional singleton at the same frame.
"""
import ctypes as c

from native_cuda import Kernel


SOURCE = br"""
extern "C" __global__ void intervals(const float *scores, const float *skip,
                                     int *out, int n, int pitches) {
    const int p = blockIdx.x;
    const int lane = threadIdx.x;
    __shared__ float dp[1024];
    __shared__ float options[128];
    __shared__ int choice[128];
    __shared__ int invalid;
    if (lane == 0) invalid = 0;
    const float *plane = scores + p*n*n;
    for (int t=n-1; t>=0; --t) {
        __syncthreads();
        const float *row = plane + t*n;
        float best = 0.0f;
        int winner = 0;
        if (t+1<n) {
            best = __fadd_rn(dp[t+1], skip[t*pitches+p]);
            if (!isfinite(best)) atomicExch(&invalid,1);
            for (int end=t+1+lane; end<n; end+=128) {
                const float v = __fadd_rn(dp[end],row[end]);
                if (!isfinite(v)) atomicExch(&invalid,1);
                if (v>best) { best=v; winner=end; }
            }
        }
        options[lane] = best;
        choice[lane] = winner;
        for (int width=64;width>0;width>>=1) {
            __syncthreads();
            if (lane < width) {
                float candidate=options[lane+width];
                int end=choice[lane+width];
                if (candidate>best || (candidate==best && end<winner)) {
                    best=candidate; winner=end;
                    options[lane]=candidate; choice[lane]=end;
                }
            }
        }
        if (lane==0) {
            const float diag=row[t];
            dp[t]=__fadd_rn(best,diag>0 ? diag : 0.0f);
            if (!isfinite(diag) || !isfinite(dp[t])) atomicExch(&invalid,1);
            out[p*n+t]=2*winner+(diag>0);
        }
    }
    __syncthreads();
    if (lane==0 && invalid) out[p*n]=-1;
}
"""


class Native(Kernel):
    def __init__(self,device):
        super().__init__(device,SOURCE,b'intervals')

    def __call__(self,scores,noise):
        import torch
        n=scores.shape[0]
        count=scores.shape[2]
        if (scores.device!=self.device or torch.cuda.current_device()!=self.device.index or noise.device!=self.device or
                scores.shape!=(n,n,count) or not 2<=n<=1024 or not 1<=count<=512
                or scores.dtype!=torch.float32 or noise.dtype!=torch.float32
                or noise.shape!=(n-1,count) or self.module is None):
            raise ValueError('Unsupported interval shape')
        matrix=scores.permute(2,1,0).contiguous()
        skip=noise.contiguous()
        output=torch.empty((count,n),device=self.device,dtype=torch.int32)
        ptr=c.c_void_p
        values=[ptr(a.data_ptr()) for a in (matrix,skip,output)]+[c.c_int(n),c.c_int(count)]
        params=(ptr*len(values))(*(c.addressof(v) for v in values))
        self.launch(count,128,torch.cuda.current_stream(self.device),params)
        result=output.cpu().numpy()
        if (result[:,0]<0).any():
            raise ValueError('Non-finite interval')
        return result
