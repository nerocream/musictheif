"""Keep the DuET release checks with a single memory-mapped set of weights."""
import json
from pathlib import Path


def load_model(device):
    import torch
    from duet import DuET
    from duet import pipeline as lib
    from engine import bundle,MANIFEST
    directory=bundle('duet')
    weights=directory/'model.safetensors'
    meta=json.loads((directory/'config.json').read_text('utf8'))
    # bundle() already verified the weight file and configuration. Retain the
    # loader's architecture, timing, release and vocabulary consistency checks.
    if (meta.get('weights_sha256')!=MANIFEST['duet']['files']['model.safetensors']
            or meta.get('format')!=lib.BUNDLE_FORMAT
            or meta.get('architecture')!=lib.DuETConfig().to_dict()
            or meta.get('core_seconds')!=lib.CORE_SECONDS
            or meta.get('history_seconds')!=lib.HISTORY_SECONDS
            or meta.get('vocabulary_sha256')!=lib._sha256(
                Path(lib.__file__).with_name('vocabulary.json'),normalize_newlines=True)):
        raise ValueError('DuET 模型和运行环境不匹配。')
    try:
        # Only empty parameter allocations need placeholders. Keep the real
        # rotary frequency buffers. TorchFunctionMode is local to this thread
        # while the independent video network may load in another thread.
        init=torch.nn.init
        fill=(init.kaiming_uniform_,init.uniform_,init.normal_,init.zeros_,
              init.ones_,init.constant_)
        class EmptyWeights(torch.overrides.TorchFunctionMode):
            def __torch_function__(self,func,types,args=(),kwargs=None):
                kwargs=kwargs or {}
                if func is torch.empty and kwargs.get('out') is None:
                    kwargs=dict(kwargs,device='meta')
                elif func in fill:
                    tensor=args[0] if args else kwargs.get('tensor')
                    if getattr(tensor,'is_meta',False):
                        return tensor
                return func(*args,**kwargs)
        with EmptyWeights():
            model=lib.DuETModel()
        parameters=lib.load_file(str(weights),device='cpu')
        model.load_state_dict(parameters,strict=True,assign=True)
        del parameters
        if any(buf.is_meta for buf in model.buffers()):
            raise NotImplementedError('Uninitialized model buffer')
    except (TypeError,RuntimeError,AttributeError):
        # Older torch builds may not expose assign or support meta tensors.
        model=None
    if model is None:
        return DuET.from_pretrained(directory,device=device,local_files_only=True)
    return DuET(model,meta,device)
