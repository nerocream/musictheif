"""One inference process per task. Only task options travel through stdin."""
from pathlib import Path
import sys,os,json
sys.path.insert(0,str(Path(__file__).resolve().parent))


def own_children():
    # A private job for the FFmpeg / MuseScore descendants of this one worker.
    # A cancelled job cannot affect the editor or other runs on this computer.
    import ctypes as c
    from ctypes import wintypes as w
    if os.name!='nt':
        return
    class Basic(c.Structure):
        _fields_=[('times',c.c_int64*2),('flags',w.DWORD),('min',c.c_size_t),
                  ('max',c.c_size_t),('count',w.DWORD),('affinity',c.c_size_t),
                  ('priority',w.DWORD),('scheduling',w.DWORD)]
    class Extended(c.Structure):
        _fields_=[('basic',Basic),('io',c.c_uint64*6),('mem',c.c_size_t*4)]
    k=c.WinDLL('kernel32')
    k.CreateJobObjectW.restype=w.HANDLE
    k.SetInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD]
    k.GetCurrentProcess.restype=w.HANDLE
    k.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE]
    job=k.CreateJobObjectW(None,None)
    info=Extended()
    info.basic.flags=0x2000
    if job and k.SetInformationJobObject(job,9,c.byref(info),c.sizeof(info)):
        k.AssignProcessToJobObject(job,k.GetCurrentProcess())


def send(kind,value):
    sys.stdout.buffer.write(('@shipu '+json.dumps([kind,str(value)],ensure_ascii=False)+'\n').encode('utf8'))
    sys.stdout.buffer.flush()


def main():
    own_children()
    args=json.loads(sys.stdin.buffer.readline().decode('utf8'))
    # A desktop left open during an update can resend this retired option
    # on every retry. Discard only that field, keeping all other checks intact.
    args.pop('audio_format',None)
    action=args.pop('action','run')
    from pipeline import process,retry_vision
    emit=lambda s:send('log',s)
    src=args.pop('src')
    if action=='retry':
        target=retry_vision
    elif action=='run':
        target=process
    else:
        raise ValueError('未知任务。')
    # Validate the handoff only. A TypeError inside an engine stage has a
    # different cause and must not be reported as an incompatible desktop.
    from inspect import signature
    try:
        signature(target).bind(src,emit=emit,**args)
    except TypeError as exc:
        raise TypeError('任务参数与识别引擎不兼容，请关闭旧窗口并重新打开应用。'+str(exc)) from None
    folder=target(src,emit=emit,**args)
    send('done',folder)


if __name__=='__main__':
    try: main()
    except Exception as exc:
        from report_privacy import redacted
        send('failed',redacted(str(exc) or type(exc).__name__))
        raise SystemExit(1)
