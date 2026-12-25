"""Inference-only Transkun interval decoder.

One clip contains independent pitch tracks. Use the original full-precision
scores. Each skip competes with every possible ending (ties go to the first,
including a skip). The model's own decoder checks the first clip of each
transcription and remains the fallback for unsupported inputs.
"""
from contextlib import contextmanager
import math
from types import MethodType

import numpy as np


def paths(words, starts):
    result=[]
    last=words.shape[1]-1
    for i,row in enumerate(words.tolist()):
        pos=starts[i] if starts is not None else 0
        if pos<0:
            raise ValueError('无效的起始帧。')
        intervals=[]
        while pos<last:
            value=row[pos]
            if value & 1:
                intervals.append((pos,pos))
            end=value>>1
            if end:
                if not pos<end<=last:
                    raise ValueError('无效的结束帧。')
                intervals.append((pos,end))
                pos=end
            else:
                pos+=1
        if row[last]&1:
            intervals.append((last,last))
        result.append(intervals)
    return result


def cpu_decisions(score,noise):
    """Use narrow tiles of the original score instead of a second quadratic buffer."""
    n,_,count=score.shape
    data=score.detach().permute(1,2,0).numpy()
    skip=noise.detach().numpy()
    columns=np.arange(count)
    diag=np.diagonal(data,axis1=0,axis2=2).copy()
    decisions=(diag>0).astype(np.int32)
    values=np.empty((count,n),dtype=np.float32)
    work=np.empty((count,n),dtype=np.float32)
    np.maximum(diag,0,out=diag)
    values[:,-1]=diag[:,-1]
    # Pack a few rows at a time, so the end alternatives are contiguous.
    for edge in range(n-1,0,-16):
        lo=max(0,edge-16)
        tile=np.ascontiguousarray(data[lo:edge,:,lo:])
        for t in range(edge-1,lo-1,-1):
            np.add(values[:,t+1],skip[t],out=work[:,t])
            np.add(tile[t-lo,:,t+1-lo:],values[:,t+1:],out=work[:,t+1:])
            choice=work[:,t:].argmax(axis=1)
            target=choice+t
            values[:,t]=work[columns,target]+diag[:,t]
            decisions[:,t]+=np.where(choice,target*2,0).astype(np.int32)
    if not np.isfinite(values).all():
        raise ValueError('无效的段落分数。')
    return decisions


def score_intervals(scorer,ctx):
    """Same inner products, scale and diagonal. Avoid expanding the diagonal."""
    import torch
    dim=scorer.size*scorer.expansionFactor
    query,key,diagonal=scorer.map(ctx).split([dim,dim,1],dim=-1)
    scores=torch.einsum('iped,ipbd->ipeb',query/math.sqrt(dim),key)
    x=torch.arange(scores.shape[-1],device=scores.device)
    scores.mul_((x[:,None]-x[None,:]).abs())
    scores.diagonal(dim1=-2,dim2=-1).add_(diagonal.squeeze(-1))
    noise=(diagonal[...,1:,0]*0.).permute(2,0,1).contiguous()
    return scores.permute(2,3,0,1),noise


class Decoder:
    def __init__(self):
        self.native=None
        self.stats=dict(verified=0,accelerated=0,fallback=None)

    def select(self,crf,original,forcedStartPos=None,forward=False):
        answers=lambda:original(forcedStartPos=forcedStartPos,forward=forward)
        if forward or self.stats['fallback']:
            return answers()
        s,b=crf.score,crf.noiseScore
        try:
            t,n,p=s.shape
            if (not 2<=t<=1024 or n!=t or b.shape!=(t-1,p) or
                    forcedStartPos is not None and len(forcedStartPos)!=p):
                return answers()
            if s.is_cuda:
                if self.native is None:
                    from .cuda_intervals import Native
                    self.native=Native(s.device)
                words=self.native(s,b)
            else:
                words=cpu_decisions(s,b)
            calculated=paths(words,forcedStartPos)
        except (ArithmeticError,ValueError,RuntimeError,OSError,AttributeError,ImportError,TypeError,IndexError) as ex:
            self.stats['fallback']=type(ex).__name__
            return answers()
        if not self.stats['verified']:
            reference=answers()
            if reference!=calculated:
                self.stats['fallback']='mismatch'
                return reference
            self.stats['verified']=1
        else:
            self.stats['accelerated']+=1
        return calculated


def _batched_attention(layer, query, key=None, value=None):
    """Fold only the independent piano grid and batch axes into SDPA's batch.

    The pinned model usually sends [batch, grid, sequence, features]. Its
    five-axis attention falls back to materializing every attention matrix.
    Keep the projections and precision, and let torch tile the four-axis form.
    """
    import torch
    k = query if key is None else key
    v = k if value is None else value
    if (torch.is_grad_enabled() or layer.training or query.ndim!=4
            or k.ndim!=4 or v.ndim!=4 or query.shape[:2]!=k.shape[:2]
            or k.shape[:3]!=v.shape[:3] or query.dtype!=torch.float32):
        return type(layer).forward(layer,query,key,value)
    def project(x,weight):
        a=(x @ weight).unflatten(-1,(layer.num_heads,layer.head_dim))
        return a.transpose(-2,-3).flatten(0,1)
    out=torch.nn.functional.scaled_dot_product_attention(
        project(query,layer.q_proj_weight),project(k,layer.k_proj_weight),
        project(v,layer.v_proj_weight))
    return layer.out_proj(out.transpose(-2,-3).reshape(*query.shape[:-1],-1))


class _Silence:
    """The pinned network has empty paths at all starts on digital silence."""
    def __init__(self,count):
        self.count=count

    def decode(self,forcedStartPos=None,forward=False):
        return [[] for _ in range(self.count)]


def _digital_silence(batch):
    # Check all samples, on both channels. A quiet or decaying tone, even
    # one nonzero sample, must enter the normal network. No dB threshold.
    if batch.ndim!=4 or batch.shape[0]!=1:
        return False
    if not batch.is_cuda and batch[...,::32,::128].count_nonzero().item():
        return False
    return not batch.count_nonzero().item()


class Intervals:
    def __init__(self,base,decoder):
        self.base=base
        self.score=base.score
        self.decoder=decoder

    def decode(self,forcedStartPos=None,forward=False):
        return self.decoder.select(self.base,self.base.decode,forcedStartPos,forward)


@contextmanager
def accelerated(net,metrics=None):
    """Adapt only the pinned inference instance. Undo all overrides on exit."""
    import torch
    from transkun.LayersTransformer import ScaledInnerProductIntervalScorer, MultiHeadAttentionKernel
    if (net.training or not getattr(net,'useInnerProductScorer',False) or
            type(net.scorer) is not ScaledInnerProductIntervalScorer or
            net.scorer.lengthScaling!='linear' or
            'forward' in vars(net.scorer) or 'processFramesBatch' in vars(net)):
        yield
        return
    decoder=Decoder()
    original=net.processFramesBatch
    checkpoint=net.backbone.useGradientCheckpoint
    def process(batch):
        # Transkun pads both ends and continues to the end of the padded
        # input. Its trailing window can consist entirely of exact zeros.
        if not torch.is_grad_enabled() and _digital_silence(batch):
            decoder.stats['silent']=decoder.stats.get('silent',0)+1
            return _Silence(len(net.targetMIDIPitch)),None
        crf,ctx=original(batch)
        if not torch.is_grad_enabled() and crf.score.dtype==crf.noiseScore.dtype==torch.float32:
            crf=Intervals(crf,decoder)
        return crf,ctx
    net.backbone.useGradientCheckpoint=False
    net.scorer.forward=MethodType(score_intervals,net.scorer)
    net.processFramesBatch=process
    attention=[]
    try:
        for layer in net.modules() if hasattr(net,'modules') else ():
            if (type(layer) is MultiHeadAttentionKernel and layer.kernel is None
                    and 'forward' not in vars(layer) and not layer.training):
                layer.forward=MethodType(_batched_attention,layer)
                attention.append(layer)
        yield
    finally:
        for layer in attention:
            del layer.forward
        del net.processFramesBatch
        del net.scorer.forward
        net.backbone.useGradientCheckpoint=checkpoint
        if decoder.native is not None:
            decoder.native.close()
        if metrics is not None:
            metrics.update(decoder.stats)
