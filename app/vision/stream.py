"""Bounded, ordered preparation of full-resolution video frames."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
from queue import Full,Queue
from threading import Event,Thread
from compute import memory_tight


def capacity(rect,device):
    # Leave cores for FFmpeg, optical flow and model inference. An 8K video
    # must not cause a queue of a dozen huge full-resolution images.
    cpus=os.cpu_count() or 1
    if rect.identity or cpus<=3 or memory_tight(896):
        return 1,1
    w,h=rect.size
    limit=max(1,min(6,(32<<20)//max(1,w*h)))
    jobs=min(3 if device=='cuda' else 2, max(1,(cpus+2)//3),limit)
    return jobs,min(limit,jobs*2)


def ordered(stream,fn,workers,capacity):
    if workers<2:
        for item in stream:
            yield fn(item)
        return
    pending=deque()
    with ThreadPoolExecutor(workers,thread_name_prefix='keyboard') as pool:
        try:
            for item in stream:
                pending.append(pool.submit(fn,item))
                if len(pending)>=capacity:
                    yield pending.popleft().result()
            while pending:
                yield pending.popleft().result()
        finally:
            for item in pending:
                item.cancel()


def _cuda_projector(rect):
    from .cuda_keyboard import Projector
    return Projector(rect)


def projected(stream,rect,device,post=None,stats=None):
    """Keep camera order. On an unsupported map or a mismatch retry the same frame on CPU."""
    def result(pic):
        return post(pic) if post else pic

    it=iter(stream)
    if device=='cuda' and not rect.identity:
        import numpy as np
        import cv2
        failures=(ImportError,AttributeError,OSError,ValueError,RuntimeError,MemoryError,cv2.error)
        try:
            gpu=_cuda_projector(rect)
        except failures as exc:
            if stats is not None:
                stats['fallback']=type(exc).__name__
        else:
            try:
                for i,frame in enumerate(it):
                    try:
                        pic=gpu(frame)
                        if i%256==0:
                            if not np.array_equal(pic,rect(frame)):
                                raise ValueError('Keyboard projection mismatch')
                            if stats is not None:
                                stats['verified']+=1
                    except failures as exc:
                        if stats is not None:
                            stats['fallback']=type(exc).__name__
                        yield result(rect(frame))
                        break
                    if stats is not None:
                        stats['cuda_frames']+=1
                    yield result(pic)
                else:
                    return
            finally:
                gpu.close()
            del gpu

    def extract(frame):
        return result(rect(frame))
    yield from ordered(it,extract,*capacity(rect,device))


@contextmanager
def ahead(stream,limit=48):
    """Overlap CPU work and GPU batches, with backpressure and exception propagation."""
    queued=Queue(limit)
    stop=Event()
    def send(ok,value):
        while not stop.is_set():
            try:
                queued.put((ok,value),timeout=.1)
                return True
            except Full:
                continue
        return False
    def feed():
        try:
            for item in stream:
                if not send(True,item):
                    return
        except BaseException as exc:
            send(False,exc)
        else:
            send(False,None)
        finally:
            close=getattr(stream,'close',None)
            if close:close()
    def consume():
        while True:
            ready,value=queued.get()
            if not ready:
                if value is not None:
                    raise value
                return
            yield value
    thread=Thread(target=feed,name='video-preparation',daemon=True)
    thread.start()
    try:
        yield consume()
    finally:
        stop.set()
        thread.join()
