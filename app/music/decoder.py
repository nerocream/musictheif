"""Optional CUDA replay adapter for the bundled DuET epoch83 decoder.

Keep the original codec, score assembly and weights. Each proposed autoregressive
sequence has to agree with a separate, teacher-forced pass of decode_aligned.
The entire window is recomputed by the stock generator on disagreement.
"""
import torch
from torch.nn import functional as F
from duet.layers import apply_rotary


class Constraints:
    def __init__(self,model):
        codec=model.codec
        device=model.bos_embedding.device
        self.lengths=torch.as_tensor(codec.tick_values['bar_length'],device=device)
        ticks=torch.as_tensor(codec.fractions,device=device)
        self.ticks=torch.arange(64,device=device)[:,None]*480+ticks[None]
        self.bars=torch.arange(codec.sizes[0],device=device)-codec.bar_offset
        self.duration=torch.arange(codec.sizes[3],device=device)>0

    def __call__(self,logits,anchor):
        scores=[a[0].float() for a in logits]
        scores[0]=scores[0].masked_fill(self.bars+anchor<0,-torch.inf)
        scores[5]=scores[5].masked_fill(self.lengths<=0,-torch.inf)
        ids=[a.argmax(-1) for a in scores]
        limit=self.lengths.index_select(0,ids[5])
        joint=scores[1][:,:,None]+scores[2][:,None,:]
        pos=joint.masked_fill(self.ticks>=limit[:,None,None],-torch.inf).flatten(1).argmax(-1)
        ids[1]=pos//scores[2].size(-1)
        ids[2]=pos%scores[2].size(-1)
        ids[3]=torch.where(ids[10].bool(),torch.zeros_like(ids[3]),
                            scores[3].masked_fill(~self.duration,-torch.inf).argmax(-1))
        return torch.stack(ids,dim=-1)


def _note_angles(rotary,query):
    # Compute both independent rotary axes once for the whole window.
    phases=[]
    for axis,period in enumerate((rotary.time_periods,rotary.pitch_periods)):
        pos=query[...,axis].float()
        if axis==1:
            pos=pos.masked_fill(~query[...,2].bool(),0.)
        cycles=torch.tensor(period,device=query.device,dtype=torch.float32)
        angle=pos[...,None]*(2*torch.pi/cycles)
        angle=torch.cat((angle,angle),-1)
        for f in (angle.cos(),angle.sin()):
            phases.append(f if axis==0 else f.masked_fill(~query[...,2,None].bool(),0.))
    return tuple(phases)


def _validate(model,batch,memory,valid,rows,prefix,anchor,choose):
    n=len(rows)
    device=rows.device
    slots=torch.arange(n,device=device)[None]
    inputs=dict(batch,decoder_input_ids=torch.cat((torch.zeros_like(rows[:1]),rows[:-1]))[None],
                decoder_input_field_mask=(slots>0)[:,:,None].expand(1,n,rows.shape[-1]),
                decoder_attention_mask=torch.ones((1,n),device=device,dtype=torch.bool),
                decoder_context=slots<prefix)
    logits=model.decode_aligned(inputs,memory,valid)
    decisions=choose(logits,anchor)
    return torch.equal(rows[prefix:],decisions[prefix:])


def _predict(model,batch,prefix,anchor,choose):
    slots=batch['query_note_slots']
    n=slots.shape[1]
    device=slots.device
    history=len(prefix)
    memory,valid,_=model.encode(batch)
    pos=model.positions(batch,memory)
    pitch=model.current_pitch(batch)
    index=torch.arange(n,device=device)
    flags=index[None]<history
    tokens=torch.zeros((n,model.codec.width),device=device,dtype=torch.long)
    if history:
        tokens[:history].copy_(prefix)
    known=torch.ones_like(tokens[None,:1],dtype=torch.bool)
    x=model.embed(tokens[None,:1],known,flags[:,:1],first=True)+pitch[:,:1]
    # Let DuET build the exact cross-attention cache and the first self-attention row.
    layers=[]
    for j,block in enumerate(model.blocks):
        stream=model.decoder_stream(j)
        q,k=pos[stream]
        cache={}
        x=block.step(x,memory[stream],valid[stream],model.rotary,cache,0,q[:,:1],k,
                     model.cross_rotary(stream))
        def pad(t):
            return F.pad(t,(0,0,0,n-1))
        layers.append((block,pad(cache['self_k']),pad(cache['self_v']),stream,
                       cache['cross_k'],cache['cross_v'],valid[stream][:,None,None,:]))
    if not history:
        hidden=model.final_norm(x)
        tokens[0]=model.constrain([h(hidden) for h in model.heads],anchor)
    cursor=torch.ones(1,dtype=torch.long,device=device)
    rotations=(*model.rotary(index.float()[None]),*model.rotary(pos['frame'][0]),
               *_note_angles(model.note_rotary,pos['note'][0]))
    factor=torch.cat(rotations,-1)
    dims=[a.shape[-1] for a in rotations]
    def step():
        previous=tokens.index_select(0,cursor-1)[None]
        context=flags.index_select(1,cursor)
        value=model.embed(previous,known,context)+pitch.index_select(1,cursor)
        ca,sa,cf,sf,ct,st,cp,sp=factor.index_select(1,cursor).split(dims,-1)
        mask=(index<=cursor)[None,None,None,:]
        for block,keys,values,stream,ck,cv,validity in layers:
            attn=block.self_attention
            split=attn._split
            y=block.norms[0](value)
            query=apply_rotary(split(attn.q_proj(y)),ca,sa)
            keys.index_copy_(2,cursor,apply_rotary(split(attn.k_proj(y)),ca,sa))
            values.index_copy_(2,cursor,split(attn.v_proj(y)))
            result=F.scaled_dot_product_attention(query,keys,values,attn_mask=mask)
            value=value+attn.o_proj(result.transpose(1,2).reshape_as(value))
            cross=block.cross_attention
            width=value.shape[-1]
            raw=split(F.linear(block.norms[1](value),cross.in_proj_weight[:width],cross.in_proj_bias[:width]))
            if stream=='note':
                t,p=raw.chunk(2,-1)
                query=torch.cat((apply_rotary(t,ct,st),apply_rotary(p,cp,sp)),-1)
            else:
                query=apply_rotary(raw,cf,sf)
            result=F.scaled_dot_product_attention(query,ck,cv,attn_mask=validity)
            value=value+cross.out_proj(result.transpose(1,2).reshape_as(value))
            value=value+block.ffn(block.norms[2](value))
        value=model.final_norm(value)
        new=choose([h(value) for h in model.heads],anchor)
        row=torch.where(context,tokens.index_select(0,cursor),new)
        tokens.index_copy_(0,cursor,row)
        cursor.add_(1)
    step()
    step()
    cursor.fill_(1)
    graph=torch.cuda.CUDAGraph()
    graph.capture_begin(capture_error_mode='thread_local')
    try:
        step()
    finally:
        graph.capture_end()
    for i in range(n-1):
        graph.replay()
    if not _validate(model,batch,memory,valid,tokens,history,anchor,choose):
        return None
    return tokens


class Runner:
    def __init__(self,model):
        if (not model.decoder_input_pitch or model.codec.width<11
                or model.bos_embedding.device.type!='cuda' or model.training):
            raise ValueError('不符合当前 DuET 执行条件。')
        self.stats={'validated':0,'native':0,'mismatches':0}
        self.net=model
        self.original=model.generate_rows
        self.choose=Constraints(model)
        self.stream=torch.cuda.Stream()
        self.fallback=False

    @torch.inference_mode()
    def __call__(self,batch,*,prefix_rows=None,prefix_known=None,anchor=0,use_cache=True):
        m=self.net
        slots=batch['query_note_slots']
        n=slots.shape[1]
        def native():
            self.stats['native']+=1
            return self.original(batch,prefix_rows=prefix_rows,prefix_known=prefix_known,
                                 anchor=anchor,use_cache=use_cache)
        if (m.training or len(slots)!=1 or not use_cache or prefix_known is not None or
            n<25 or n>1024 or self.fallback or prefix_rows is None):
            return native()
        if (len(prefix_rows)>n or (slots<0).any() or (slots>=batch['note_pitch'].shape[1]).any()
                or not batch['note_mask'].gather(1,slots).all() or (slots[:,1:]<=slots[:,:-1]).any()):
            return native()
        default=torch.cuda.current_stream()
        self.stream.wait_stream(default)
        try:
            with torch.cuda.stream(self.stream):
                result=_predict(m,batch,prefix_rows,anchor,self.choose)
        except (RuntimeError,ValueError,AttributeError,TypeError,IndexError,AssertionError) as exc:
            self.stats['fallback']=type(exc).__name__
            self.fallback=True
            result=None
        finally:
            default.wait_stream(self.stream)
        if result is None:
            if not self.fallback:
                self.stats['mismatches']+=1
            return native()
        self.stats['validated']+=1
        result.record_stream(default)
        return result
