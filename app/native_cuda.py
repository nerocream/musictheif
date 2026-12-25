"""Small optional CUDA module loader for the existing Windows PyTorch installation."""
import ctypes as c
from functools import lru_cache
from pathlib import Path
import sys


def _call(fn,*args):
    status=fn(*args)
    if status:
        raise RuntimeError(f'{fn.__name__} failed {status}')


@lru_cache(2)
def _compile(path,source,symbol):
    # Only the two fixed kernels supplied by the application are used here.
    library=c.WinDLL(str(path))
    prog=c.c_void_p()
    _call(library.nvrtcCreateProgram,c.byref(prog),source,symbol+b'.cu',0,None,None)
    try:
        options=(c.c_char_p*2)(b'--gpu-architecture=compute_75',b'--fmad=false')
        _call(library.nvrtcCompileProgram,prog,len(options),options)
        size=c.c_size_t()
        _call(library.nvrtcGetPTXSize,prog,c.byref(size))
        text=c.create_string_buffer(size.value)
        _call(library.nvrtcGetPTX,prog,text)
        return text
    finally:
        library.nvrtcDestroyProgram(c.byref(prog))


class Kernel:
    def __init__(self,device,source,symbol):
        import torch
        if sys.platform!='win32' or device.index!=torch.cuda.current_device():
            raise OSError('Unsupported device')
        if torch.cuda.get_device_capability(device)<(7,5):
            raise OSError('CUDA backend unavailable')
        self.device=device
        lib=Path(torch.__file__).resolve().parent/'lib'/'nvrtc64_120_0.dll'
        if not lib.is_file():
            raise OSError('No bundled NVRTC')
        # Materialize the selected torch primary context before the driver
        # module load, even if the caller has not yet allocated a CUDA tensor.
        torch.empty(1,device=device)
        self.driver=c.WinDLL('nvcuda.dll',winmode=0x800)
        self.module=c.c_void_p()
        self.fn=c.c_void_p()
        code=_compile(lib,source,symbol)
        _call(self.driver.cuModuleLoadData,c.byref(self.module),code)
        try:
            _call(self.driver.cuModuleGetFunction,c.byref(self.fn),self.module,symbol)
        except Exception:
            self.close()
            raise

    def close(self):
        if self.module:
            self.driver.cuModuleUnload(self.module)
            self.module=None

    def launch(self,blocks,threads,stream,params):
        if self.module is None:
            raise RuntimeError('CUDA module unavailable')
        _call(self.driver.cuLaunchKernel,self.fn,blocks,1,1,threads,1,1,0,
              c.c_void_p(stream.cuda_stream),params,None)
