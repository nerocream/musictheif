"""Send existing score events ahead to the FluidSynth audio sample clock.

The synth calls its own sequencer from the renderer. No Python callback runs
on the audio driver thread. Only the player worker accesses this wrapper.
"""
from bisect import bisect_right
import ctypes as c
from time import monotonic


class SynthClock:
    def __init__(self,piano):
        self.lib=lib=piano.lib
        self.seq=self.event=None
        self.dest=-1
        self.piano=piano
        ptr,num,short,uint=c.c_void_p,c.c_int,c.c_short,c.c_uint
        def declare(name,result,*args):
            f=getattr(lib,name)
            f.restype,f.argtypes=result,args
        declare('new_fluid_sequencer2',ptr,num)
        declare('delete_fluid_sequencer',None,ptr)
        declare('fluid_sequencer_register_fluidsynth',short,ptr,ptr)
        declare('fluid_sequencer_unregister_client',None,ptr,short)
        declare('fluid_sequencer_get_tick',uint,ptr)
        declare('fluid_sequencer_send_at',num,ptr,ptr,uint,num)
        declare('fluid_sequencer_remove_events',None,ptr,short,short,num)
        declare('new_fluid_event',ptr)
        declare('delete_fluid_event',None,ptr)
        declare('fluid_event_set_dest',None,ptr,short)
        declare('fluid_event_noteon',None,ptr,num,short,short)
        declare('fluid_event_noteoff',None,ptr,num,short)
        declare('fluid_event_control_change',None,ptr,num,short,num)
        try:
            self.seq=lib.new_fluid_sequencer2(0)
            self.event=lib.new_fluid_event()
            if not self.seq or not self.event:raise OSError('钢琴回放时钟初始化失败。')
            self.dest=lib.fluid_sequencer_register_fluidsynth(self.seq,piano.synth)
            if self.dest<0:raise OSError('钢琴音色无法连接回放时钟。')
            lib.fluid_event_set_dest(self.event,self.dest)
        except Exception:
            self.close()
            raise

    def tick(self):
        return self.lib.fluid_sequencer_get_tick(self.seq)

    def clear(self):
        self.lib.fluid_sequencer_remove_events(self.seq,-1,self.dest,-1)

    def close(self):
        # The driver must be stopped before unregistering the sample timer.
        if self.seq:
            if self.dest>=0:self.lib.fluid_sequencer_unregister_client(self.seq,self.dest)
            self.lib.delete_fluid_sequencer(self.seq)
            self.seq=None
        if self.event:
            self.lib.delete_fluid_event(self.event)
            self.event=None

    def _send(self,tick):
        # send_at copies the event. Use absolute milliseconds to avoid drift.
        if self.lib.fluid_sequencer_send_at(self.seq,self.event,tick,1)<0:
            raise OSError('钢琴回放事件未能排入音频时钟。')

    def press(self,channel,key,velocity):
        ch,k=self.piano.route(channel,key)
        self.lib.fluid_event_noteon(self.event,ch,k,velocity)
        self._send(self.at)

    def lift(self,channel,key):
        ch,k=self.piano.route(channel,key)
        self.lib.fluid_event_noteoff(self.event,ch,k)
        self._send(self.at)

    def pedal(self,channel,down):
        # A pedal lift and re-press at one boundary need a definite order.
        tick=self.at-int(not down and self.repedal)
        for ch in (channel,channel+2,channel+4):
            self.lib.fluid_event_control_change(self.event,ch,64,127 if down else 0)
            self._send(max(0,tick))


class SilentStart(OSError):
    def __init__(self,position):
        self.position=position
        super().__init__('钢琴音源未能发声，请切换音色或检查音源文件。')


class ScheduledRun:
    """Bound outstanding work, including on very long scores and rapid seeks."""
    AHEAD_MS=2000
    LEAD_MS=15
    REFILL_S=.04
    STALL_S=.55
    ROUTE_S=1.

    def __init__(self,clock,run):
        self.clock=clock
        self.run=run
        self.last_tick=clock.tick()
        now=monotonic()
        self.advanced_at=now
        self.route_check=now+self.ROUTE_S
        self.retried_at=None
        piano=getattr(clock,'piano',None)
        self.sounding=getattr(piano,'sounding',None) if getattr(piano,'driver',None) else None
        self.first_sound=None
        self.misses=0
        self.last_check=None
        self.first=self.last_tick+self.LEAD_MS
        self.speed=run.speed
        self._seek(run.offset)
        run.sync_audio(run.offset,0.)

    def _seek(self,position):
        self.offset=position
        self.next=self.run.line.frame_index(position)
        self.applied=self.next
        self.playing=set()
        self.pedal=False
        self.end=self._time(self.run.line.duration)

    def _time(self,pos):
        # A second rate change can arrive within the very same audio tick.
        # Never put an upcoming event on a tick that already ran.
        if pos<=self.offset:return self.first
        return self.first+max(1,round(1000*(pos-self.offset)/self.speed))

    def _recover_gap(self,tick):
        # If the worker was completely blocked for longer than the queue,
        # reconstruct only the current keys, never dump expired notes at once.
        times=self.run.line.times
        if self.next>=len(times) or self._time(times[self.next])>=tick-30:
            return False
        self.clock.piano.silence(0)
        start=self.clock.tick()+self.LEAD_MS
        position=self.offset+(start-self.first)*self.speed/1000.
        self.first=start
        self._seek(min(self.run.line.duration,position))
        return True

    def retime(self,speed):
        # Discard only events that have not sounded. Keep held voices and the
        # pedal in the synth, and reconstruct the state *before* the next frame.
        clock=self.clock
        clock.clear()
        tick=clock.tick()
        line=self.run.line
        if not self._recover_gap(tick) and tick>=self.first and self.next:
            # Quantize with the same old clock as fill(). A note at 145.4 ms
            # already sounded at 145 ms. Re-queuing it would strike twice.
            self.applied=bisect_right(line.times,tick,lo=self.applied,hi=self.next,key=self._time)
            self.offset=min(line.duration,self.offset+(tick-self.first)*self.speed/1000.)
            self.first=tick
            frame=self.run.frame(self.applied-1)
            self.playing=set(frame.active)
            self.pedal=frame.pedal
            self.next=self.applied
        else:self._seek(self.offset)
        self.speed=speed
        self.end=self._time(line.duration)

    def _stream_tick(self):
        tick=self.clock.tick()
        now=monotonic()
        if tick!=self.last_tick:
            self.last_tick=tick
            self.advanced_at=now
        stalled=now-self.advanced_at>self.STALL_S
        piano=getattr(self.clock,'piano',None)
        changed=False
        if now>=self.route_check:
            self.route_check=now+self.ROUTE_S
            if getattr(piano,'driver',None) and hasattr(piano,'route_changed'):
                changed=piano.route_changed()
        if not stalled and not changed:return tick
        # A driver can exit without clearing its native handle. Retry once
        # per failure, never spin if the replacement also stops immediately.
        if (not hasattr(piano,'reconnect') or
                (stalled and self.retried_at is not None and now-self.retried_at<3.)):
            raise OSError('音频设备已停止响应，请检查 Windows 音频输出后重试。')
        piano.reconnect()
        self.advanced_at=monotonic()
        self.route_check=self.advanced_at+self.ROUTE_S
        if stalled:self.retried_at=self.advanced_at
        self.last_tick=self.clock.tick()
        return self.last_tick

    def _check_sound(self,tick,position):
        # A running stream can still contain no voices. Check actual attacks,
        # not volume: rests, very short notes and quiet dynamics are legitimate.
        if not self.sounding or self.first_sound is None or position<self.first_sound:return
        if self.sounding() or position-self.first_sound>2.*self.speed:
            self.sounding=None
            return
        line=self.run.line
        index=line.frame_index(position)
        frame=self.run.frame(index)
        attack=max(self.offset,line.times[index])
        if not frame.active or (not frame.attacks and attack>self.offset):return
        if not 12<=tick-self._time(attack)<=180:return
        if self.last_check is not None and tick-self.last_check<25:return
        self.last_check=tick
        self.misses+=1
        if self.misses>=3:raise SilentStart(self.first_sound)

    def fill(self,emit):
        clock=self.clock
        tick=self._stream_tick()
        self._recover_gap(tick)
        limit=tick+self.AHEAD_MS
        line=self.run.line
        while self.next<len(line.times):
            at=self._time(line.times[self.next])
            if at>limit:break
            frame=self.run.frame(self.next)
            if self.sounding and self.first_sound is None and frame.active:
                self.first_sound=max(self.offset,line.times[self.next])
            clock.at=at
            clock.repedal=frame.repedal
            self.playing,self.pedal=emit(clock,self.playing,self.pedal,frame)
            self.next+=1
        if tick>=self.end:
            self.run.sync_audio(line.duration,0.)
            return 0.
        position=self.offset+max(0,tick-self.first)*self.speed/1000.
        self._check_sound(tick,position)
        self.run.sync_audio(position,self.REFILL_S)
        return min(self.REFILL_S,(self.end-tick)/1000.)
