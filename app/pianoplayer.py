"""Piano playback in score time. Optional performances refine rapid gestures."""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from math import isfinite
from queue import Empty, Queue
import sys
from threading import Thread
# Windows Python 3.11 monotonic() is GetTickCount64 (~15.6 ms). Use the
# performance counter for both scheduling and drawing the playhead.
from time import perf_counter as monotonic, sleep
import xml.etree.ElementTree as ET
from soundfonts import Voice

# MusicXML numeric dynamics are percentages of MIDI forte (90). Use text
# dynamics only when no numeric value was supplied for that note/direction.
LEVELS={'pppp':24, 'ppp':33, 'pp':44, 'p':57, 'mp':70, 'mf':82,
        'f':96, 'ff':108, 'fff':120, 'ffff':127}


def velocity_of(value,default):
    if value is None:return default
    try:return max(1,min(127,round(float(value)*.9)))
    except (ValueError,TypeError,OverflowError):return default


@dataclass(frozen=True)
class Frame:
    """The sounding pitches and their velocities after events at this instant."""
    active: dict
    attacks: frozenset
    pedal: bool = False
    repedal: bool = False


class NoteSequence:
    """Common clock for a score, a performance excerpt or a written comparison."""
    @classmethod
    def excerpt(cls, rows):
        notes=[]
        for start,length,key,velocity in rows:
            start=max(0.,float(start))
            end=min(15.,start+float(length))
            if start<end and 0<=key<=127:
                notes.append((start,end,int(key),max(1,min(127,round(velocity)))))
        if not notes:
            raise ValueError('这个小节没有可试听的音符。')
        return cls(notes,max(n[1] for n in notes)+.27)

    def __init__(self, notes, duration, *, pedals=None):
        self.duration = duration
        # Use pitch counts across voices. A short unison must not release a long one.
        events = defaultdict(list)
        for start,end,key,v in notes:
            events[start].append((1,key,v))
            events[end].append((-1,key,v))
        pedals = pedals or {}
        self.times = sorted(set(events)|set(pedals)|{0.,self.duration})
        # Rounding a short final note can otherwise put its key-up a fraction
        # of a tick past the clock limit, spinning forever on the last frame.
        self.duration = self.times[-1]
        self.frames = []
        held, active = defaultdict(int), {}
        down = False
        for t in self.times:
            attacks = set()
            for delta,key,v in sorted(events[t]):
                held[key] += delta
                if delta>0:
                    attacks.add(key)
                    active[key] = v
                elif not held[key]:
                    active.pop(key,None)
            edges = pedals.get(t, ())
            if edges:down = edges[-1]
            self.frames.append(Frame(active.copy(),frozenset(attacks),down,len(edges)>1))

    def frame_index(self, pos):
        return max(0,bisect_right(self.times,pos)-1)


class Timeline(NoteSequence):
    """Immutable playback snapshot. The audio thread never reads the live score."""
    @classmethod
    def printed(cls, xml, *, articulation=None):
        from scoreedit import Notation
        return cls(Notation(ET.parse(xml).getroot()),xml,articulation=articulation)

    def __init__(self, score, xml=None, *, articulation=None):
        from scorevideo.clock import for_playback
        self.clock_source,contexts = (for_playback(score,xml or getattr(score,'source',None))
                                      or (None,score.contexts))
        self.bars = [round(c.seconds, 7) for c in contexts]
        self.numbers = [c.number for c in contexts]
        self.starts, self.pitches, self.chords, self.velocities = {}, {}, {}, {}
        self.bar_notes = [[] for _ in self.bars]
        self.graces = {}
        self.grace_heads = {}
        self.grace_bars = {}
        self.lead_ins = {}
        fixed = set()
        self.beats = []
        self.ticks = []
        self.generation = score.generation
        notes, ties, marks = [], {}, []
        tones = {}
        has_ornaments = False
        cues = defaultdict(list)
        velocity = 76
        for i, (ctx, measure, items) in enumerate(zip(contexts, score.bars, score.by_bar)):
            beat = ctx.attributes.findtext('time/beat-type') or '4'
            unit = 4 * ctx.divisions / max(1, int(beat))
            self.beats.append(unit)
            self.ticks.append(tuple(ctx.clock))
            dynamics = [(0, velocity)]
            cursor = 0
            for e in measure:
                if e.tag in ('note','forward','backup') and e.find('chord') is None:
                    cursor += int(e.findtext('duration','0')) * (-1 if e.tag=='backup' else 1)
                sound = e if e.tag=='sound' else e.find('sound') if e.tag=='direction' else None
                dyn=e.find('./direction-type/dynamics') if e.tag=='direction' else None
                marked=LEVELS.get(dyn[0].tag) if dyn is not None and len(dyn) else None
                level=velocity_of(sound.get('dynamics') if sound is not None else None,marked)
                if level is not None:
                    offset = cursor + int(float(e.findtext('offset','0')))
                    dynamics.append((max(0,offset), level))
            dynamics.sort(key=lambda pair:pair[0])
            velocity = dynamics[-1][1]
            for n in sorted(items,key=lambda item:item.start):
                start = round(ctx.seconds + ctx.elapsed(n.start), 7)
                end = round(ctx.seconds + ctx.elapsed(n.start+n.length), 7)
                self.starts[n.uid] = start
                self.pitches[n.uid] = n.midi
                if n.visible:
                    cues[start].append(n.uid)
                    self.bar_notes[i].append(n.uid)
                if n.rest or not 0 <= n.midi <= 127:
                    continue
                marked = next(v for tick,v in reversed(dynamics) if tick<=n.start)
                value = velocity_of(n.elem.get('dynamics'),marked)
                prev = ties.pop(n.uid,None)
                if prev is not None and abs(prev[1]-start)<.001:
                    prev[1] = end
                    tone = prev
                else:
                    # Short ornaments sound before the beat where there is room.
                    if not n.length:
                        at=start
                        start,end = max(0.,at-.075), max(.055,at)
                        if n.elem.find("grace[@slash='yes']") is not None:
                            try:
                                tick=next(pt[2] for pt in reversed(ctx.clock) if pt[0]<=n.start)
                                a,b=(float(n.elem.get(key,''))*tick for key in ('attack','release'))
                                if -.22<=a<=.075 and .012<=b-a<=.24 and at+a>=0:
                                    start,end=round(at+a,7),round(at+b,7)
                                    fixed.add(n.uid)
                            except (ValueError,StopIteration):
                                pass
                    if n.length and n.elem.get('release') is not None:
                        from music.strikes import shortened
                        delta=shortened(n)
                        if delta:
                            end=round(ctx.seconds+ctx.elapsed(n.start+n.length+delta),7)
                    tone = [start,max(start+.015,end),n.midi,value]
                    notes.append(tone)
                    if not n.length and n.elem.find('grace') is not None:
                        self.graces[n.uid]=tuple(tone)
                if n.tied_out:
                    following = score.tie_edges()[1].get(n.uid)
                    if following is not None:
                        ties[following.uid] = tone
                tones[n.uid] = tone
                if not has_ornaments and n.elem.find('notations/ornaments') is not None:
                    has_ornaments = True
                for mark in n.elem.iterfind('notations/glissando'):
                    marks.append((n,tone,mark))
                self.velocities[n.uid] = tone[3]
                self.chords.setdefault(n.anchor,{})[n.midi] = tone[3]
                self.chords[n.uid] = self.chords[n.anchor]
        self.glissandi = {}
        if marks:
            from glissando import realize
            self.glissandi = realize(score,xml or getattr(score,'source',None),marks,notes,self.starts)
        self.ornaments = {}
        self._partners = {}
        if has_ornaments:
            from ornaments import realize
            self.ornaments = realize(score,contexts,tones,notes,self._partners)
        from rapid import recording, shape
        source = xml or getattr(score,'source',None)
        measured = None
        if self.graces:
            if articulation is None:
                measured = recording(source,score)
            else:
                # During initial verification the new analysis files are not
                # published yet. Use the rows for this exact in-memory edition.
                measured = ({r['xml_index']:r for r in articulation if r.get('xml_index') is not None},
                            [r for r in articulation if r.get('xml_index') is None])
        self.rapid = shape(score,source,tones,self.starts,self.ornaments,
                           measured[0] if measured is not None else None)
        from playback_marks import rolls, sustain
        self.rolls = rolls(score,tones,self.starts,self.rapid.keys() | self.ornaments.keys(),contexts)
        if self.graces:
            from grace_notes import realize
            reserved = self.rapid.keys() | self.rolls.keys() | self.ornaments.keys() | self.glissandi.keys()
            reserved.update(stop for stop,_,_ in self.glissandi.values())
            self.grace_heads,self.grace_bars = realize(
                score,tones,self.starts,self.graces,fixed,reserved,measured)
            for uid,(a,_,key,v) in self.graces.items():
                self.velocities[uid] = self.chords[uid][key] = v
                bar = self.bar_at(self.starts[uid])
                if self.starts[uid]==self.bars[bar] and a<self.bars[bar]:
                    self.lead_ins[bar] = min(a,self.lead_ins.get(bar,a))
        if self.rapid or self.rolls or self.graces:
            # Keep printed positions for indexing. The cursor follows audible
            # attacks when a staggered pair was printed on a single beat.
            adjusted = defaultdict(list)
            for at,ids in cues.items():
                for uid in ids:
                    adjusted[self.sounding_start(uid)].append(uid)
            cues = adjusted
        last = contexts[-1]
        self.written_end = last.seconds + last.elapsed(score.spans[-1])
        if any('release' in n.elem.attrib for n in score.by_bar[-1]):
            from music.ending import extension
            ending = extension(score)
            if ending:
                chord,ticks,_ = ending
                for n in chord:
                    if n.uid in tones:
                        tones[n.uid][1] = round(self.written_end+ticks*last.clock[-1][2],7)
        self.duration = round(max(self.written_end,
                                  max((n[1] for n in notes),default=0)),7)
        if not isfinite(self.duration) or self.duration<=0:
            raise ValueError('当前乐谱没有可以播放的时值。')
        self.cue_times = sorted(cues)
        self.cues = [tuple(sorted(cues[t],key=lambda u:self.pitches[u] is None)) for t in self.cue_times]
        super().__init__(notes,self.duration,pedals=sustain(score,contexts,self.duration))

    def bar_entry(self, index):
        """Include anticipated graces only for an explicit jump by measure."""
        return self.lead_ins.get(index,self.bars[index])

    def entry_frames(self, pos):
        """An explicit lead-in seek must not re-strike the previous bar's tail.

        Keep notes tied through the downbeat. Only override the few frames
        before it, so uninterrupted playback always uses the complete score.
        """
        bar = self.cursor_bar(pos)
        if pos!=self.lead_ins.get(bar):return {}
        first = self.frame_index(pos)
        last = self.frame_index(self.bars[bar])
        tail = self.frames[first].active.keys()-self.frames[first].attacks
        tail -= self.frames[last].active.keys()-self.frames[last].attacks
        adjusted = {}
        for i in range(first,last):
            f = self.frames[i]
            tail.intersection_update(f.active)
            tail.difference_update(f.attacks)
            if not tail:break
            keys = {k:v for k,v in f.active.items() if k not in tail}
            adjusted[i] = Frame(keys,f.attacks,f.pedal,f.repedal)
        return adjusted

    def sounding_start(self, uid):
        if uid in self.grace_heads:return self.grace_heads[uid]
        if uid in self.rolls:return self.rolls[uid][0]
        if uid in self.graces:return self.graces[uid][0]
        return self.rapid[uid][0] if uid in self.rapid else self.starts[uid]

    def ornament_preview(self, uid, duration, whole_chord, dynamics):
        """Clip a written ornament to the note-preview setting, without seeking."""
        if not self.ornaments or duration<=0:return None
        group=self.chords[uid]
        ids=({k for k in self.ornaments if self.chords[k] is group}
             if whole_chord else {uid} if uid in self.ornaments else set())
        if not ids:return None
        plain=set(group)-{self.pitches[i] for i in ids} if whole_chord else set()
        paired={self._partners[i] for i in ids if i in self._partners}
        if whole_chord and paired:
            other=self.chords[next(iter(paired))]
            paired.update(k for k in self.ornaments if self.chords[k] is other)
        strokes=[row for k in ids|paired for row in self.ornaments[k]]
        offset=min(a for a,_,_,_ in strokes)
        rows=[(a-offset,min(z-offset,duration),key,v if dynamics else 82)
              for a,z,key,v in strokes if a-offset<duration-.002]
        rows.extend((0.,duration,key,group[key] if dynamics else 82) for key in plain)
        return NoteSequence(rows,duration) if rows else None

    def cue(self, pos):
        if not self.cues:
            return ()
        return self.cues[max(0,bisect_right(self.cue_times,pos)-1)]

    def bar_at(self, pos):
        return max(0,bisect_right(self.bars,pos)-1)

    def cursor_bar(self, pos):
        """Follow a lead-in onto its printed page without changing the meter."""
        bar = self.bar_at(pos)
        if bar+1 in self.lead_ins and pos>=self.lead_ins[bar+1]:
            return bar+1
        return bar

    def location(self, pos):
        bar = self.cursor_bar(min(pos,max(0.,self.duration-.0001)))
        seconds = max(0.,min(pos,self.written_end-.0001)-self.bars[bar])
        tick,base,scale = next((x for x in reversed(self.ticks[bar]) if x[1]<=seconds),self.ticks[bar][0])
        beat = 1+int(max(0,tick+(seconds-base)/scale+.00001)/self.beats[bar])
        return bar,beat


def play_frame(piano,playing,pedal,frame):
    """Apply the same pedal and repeat-key order in playback and offline review."""
    active=set(frame.active)
    attacks=frame.attacks | (active-playing)
    if pedal and (not frame.pedal or frame.repedal):
        piano.pedal(0,False)
        pedal=False
    for k in (playing-active)|(playing & attacks):piano.lift(0,k)
    if frame.pedal and not pedal:
        piano.pedal(0,True)
        pedal=True
    for k in attacks:piano.press(0,k,frame.active[k])
    return active,pedal


class Piano:
    """Independent synth channels for the score and user key presses."""
    def __init__(self, voice=Voice(), *, inspect=False):
        import ctypes as c
        from engine import bundle, checked
        self.voice = voice
        tools = bundle('piano')
        home = tools/'fluidsynth/fluidsynth-v2.6.4-win10-x64-cpp11/bin'
        font = voice.path or tools/'mscore-dist/MuseScore 4/sound/MS Basic.sf3'
        if voice.path and not inspect:
            try:checked(font,voice.digest)
            except (ValueError,OSError):
                raise OSError('找不到音源副本或文件已更改，请重新导入。') from None
        self.settings = self.synth = self.driver = self.clock = None
        self.endpoint = None
        self.checked_at = 0.
        self.lib = lib = c.CDLL(str(home/'libfluidsynth-3.dll'))

        ptr, num, txt, val = c.c_void_p,c.c_int,c.c_char_p,c.c_double
        def declare(name, result, *parameters):
            fn = getattr(lib,name)
            fn.restype,fn.argtypes = result,parameters
        declare('new_fluid_settings',ptr)
        declare('delete_fluid_settings',None,ptr)
        declare('fluid_settings_setint',num,ptr,txt,num)
        declare('fluid_settings_setnum',num,ptr,txt,val)
        declare('fluid_settings_setstr',num,ptr,txt,txt)
        declare('new_fluid_synth',ptr,ptr)
        declare('delete_fluid_synth',None,ptr)
        declare('fluid_synth_sfload',num,ptr,txt,num)
        declare('fluid_synth_get_sfont_by_id',ptr,ptr,num)
        declare('fluid_sfont_iteration_start',None,ptr)
        declare('fluid_sfont_iteration_next',ptr,ptr)
        declare('fluid_preset_get_banknum',num,ptr)
        declare('fluid_preset_get_num',num,ptr)
        declare('fluid_preset_get_name',txt,ptr)
        declare('fluid_synth_pin_preset',num,ptr,num,num,num)
        declare('fluid_synth_program_select',num,ptr,num,num,num,num)
        declare('fluid_synth_pitch_wheel_sens',num,ptr,num,num)
        declare('fluid_synth_pitch_bend',num,ptr,num,num)
        declare('fluid_synth_noteon',num,ptr,num,num,num)
        declare('fluid_synth_get_active_voice_count',num,ptr)
        declare('fluid_synth_noteoff',num,ptr,num,num)
        declare('fluid_synth_cc',num,ptr,num,num,num)
        declare('fluid_synth_all_sounds_off',num,ptr,num)
        declare('fluid_synth_write_s16',num,ptr,num,ptr,num,num,ptr,num,num)
        declare('new_fluid_audio_driver',ptr,ptr,ptr)
        declare('delete_fluid_audio_driver',None,ptr)
        self.settings = s = lib.new_fluid_settings()
        if not s:
            raise OSError('无法初始化钢琴音色设置。')
        try:
            lib.fluid_settings_setnum(s,b'synth.sample-rate',48000.)
            lib.fluid_settings_setnum(s,b'synth.gain',1.2)
            # A single sustained piano key can use four sample voices.
            for k,v in [(b'synth.dynamic-sample-loading',1),(b'synth.polyphony',384),(b'synth.chorus.active',0),
                        (b'synth.reverb.active',0),(b'audio.period-size',256),(b'audio.periods',5)]:
                lib.fluid_settings_setint(s,k,v)
            self.synth = lib.new_fluid_synth(s)
            if not self.synth:
                raise OSError('无法初始化钢琴合成器。')
            self.sf = sf = lib.fluid_synth_sfload(self.synth,str(font).encode('utf8'),0)
            if sf<0:
                raise OSError('无法加载 SoundFont 音源。')
            if inspect:return
            if voice.path and lib.fluid_synth_pin_preset(self.synth,sf,voice.bank,voice.program)<0:
                raise OSError('无法加载所选音色的采样，请选择其他音色。')
            # MS Basic's acoustic piano samples end at C8. Keep independent
            # transposed channels for the extremes of the 128-key MIDI view.
            for ch in range(6):
                if lib.fluid_synth_program_select(self.synth,ch,sf,voice.bank,voice.program)<0:
                    raise OSError('没有找到所选音色。')
                if ch>=2:
                    lib.fluid_synth_pitch_wheel_sens(self.synth,ch,48)
                    lib.fluid_synth_pitch_bend(self.synth,ch,4096 if ch<4 else 12288)
        except Exception:
            self.close()
            raise

    def presets(self):
        lib = self.lib
        sf = lib.fluid_synth_get_sfont_by_id(self.synth,self.sf)
        if not sf:raise OSError('音源中没有可用的音色。')
        result = []
        lib.fluid_sfont_iteration_start(sf)
        while preset := lib.fluid_sfont_iteration_next(sf):
            raw = lib.fluid_preset_get_name(preset) or b''
            try:name = raw.decode('utf8')
            except UnicodeDecodeError:
                try:name = raw.decode('gb18030')
                except UnicodeDecodeError:name = raw.decode('cp1252','replace')
            result.append((lib.fluid_preset_get_banknum(preset),lib.fluid_preset_get_num(preset),name))
        return result

    def _ready(self):
        # Driver creation can succeed before its first buffer is submitted.
        # Check for a *new* buffer, including after speculative preparation.
        if self.clock is None:return True
        start=self.clock.tick()
        until=monotonic()+.35
        while monotonic()<until:
            sleep(.004)
            if self.clock.tick()!=start:
                self.checked_at=monotonic()
                return True
        return False

    def route_changed(self):
        if not self.endpoint:return False
        from audio_output import default_output
        current=default_output()
        return current is not None and current!=self.endpoint

    def connect(self):
        if self.driver:
            # Chords, drags and rapid seeks share a recently verified stream.
            if monotonic()-self.checked_at<.10:return
            if not self.route_changed() and self._ready():return
            self.disconnect()
        # The bundled synth always uses the sample clock. Do not silently
        # start a wall-clock run if its native sequencer failed to register.
        if type(self) is Piano and self.clock is None:
            from playback_clock import SynthClock
            self.clock=SynthClock(self)
        from audio_output import default_output
        endpoint=default_output()
        for name in (b'wasapi',b'dsound',b'waveout'):
            if self.lib.fluid_settings_setstr(self.settings,b'audio.driver',name)<0:
                continue
            self.driver = self.lib.new_fluid_audio_driver(self.settings,self.synth)
            if not self.driver:continue
            if self._ready():
                self.endpoint=endpoint
                return
            self.disconnect()
        raise OSError('没有响应的播放设备，请检查 Windows 音频输出后重试。')

    def reconnect(self):
        # Reuse the synth, pending events, pedal and sample timer. The timer
        # stops with the old driver and resumes at the same sample on the new one.
        self.disconnect()
        self.connect()

    def sounding(self):
        return self.lib.fluid_synth_get_active_voice_count(self.synth)>0

    def route(self,channel,key):
        if key<(21 if self.voice.path else 12):return channel+2,key+24
        if key>108:return channel+4,key-24
        return channel,key

    def press(self,channel,key,velocity):
        channel,key=self.route(channel,key)
        self.lib.fluid_synth_noteon(self.synth,channel,key,velocity)

    def lift(self,channel,key):
        channel,key=self.route(channel,key)
        self.lib.fluid_synth_noteoff(self.synth,channel,key)

    def pedal(self,channel,down):
        for ch in (channel,channel+2,channel+4):
            self.lib.fluid_synth_cc(self.synth,ch,64,127 if down else 0)

    def silence(self,channel):
        if channel==0 and self.clock:self.clock.clear()
        self.pedal(channel,False)
        for ch in (channel,channel+2,channel+4):
            self.lib.fluid_synth_all_sounds_off(self.synth,ch)

    def disconnect(self):
        if self.driver:self.lib.delete_fluid_audio_driver(self.driver)
        self.driver = self.endpoint = None
        self.checked_at = 0.

    def close(self):
        self.disconnect()
        if self.clock:
            self.clock.close()
            self.clock=None
        if self.synth:self.lib.delete_fluid_synth(self.synth)
        if self.settings:self.lib.delete_fluid_settings(self.settings)
        self.settings = self.synth = self.driver = None


@dataclass
class Run:
    line: NoteSequence
    offset: float
    speed: float
    origin: float | None = None
    error: str = ''

    def __post_init__(self):
        self._audio = None
        self.retried = False
        self.entry = self.line.entry_frames(self.offset) if isinstance(self.line,Timeline) else {}

    def retry_from(self,position):
        self.retried=True
        self.origin=None
        self.offset=position
        self.entry=self.line.entry_frames(position) if isinstance(self.line,Timeline) else {}
        self.sync_audio(position,0.)

    def frame(self, index):
        return self.entry.get(index,self.line.frames[index])

    def sync_audio(self,rendered,interval):
        # Publish one immutable snapshot. Qt never touches native pointers,
        # and can interpolate only samples the renderer has actually consumed.
        rendered=min(self.line.duration,rendered)
        start=max(self.position(),rendered-interval*self.speed)
        self._audio=(min(start,rendered),rendered,monotonic(),self.speed)

    def position(self):
        audio=self._audio
        if audio is not None:
            start,limit,stamp,speed=audio
            return min(limit,start+max(0.,monotonic()-stamp)*speed)
        if self.origin is None:return self.offset
        return min(self.line.duration,self.offset+max(0.,monotonic()-self.origin)*self.speed)

    def change_rate(self,speed):
        now=monotonic()
        if self.origin is not None and now>=self.origin:
            self.offset=self.position()
            self.origin=now
        self.speed=speed


class Player:
    """Schedule note events outside Qt. Reposition by reconstructing held keys."""
    IDLE_RELEASE = 45.
    DEVICE_RELEASE = 8.

    def __init__(self, on_error, factory=None, *, voice=Voice(), on_fallback=None, on_notice=None):
        self.factory = factory or Piano
        self.on_notice = on_notice
        self.voice = voice
        self.on_fallback = on_fallback
        self.queue = Queue()
        self.worker = None
        self.retiring = None
        self.request = None
        self.preview_id = 0
        self.on_error = on_error

    def _open(self):
        if self.voice == Voice():
            return self.factory()
        try:
            return self.factory(self.voice)
        except Exception as exc:
            # A missing user file must not disable the score or the keyboard.
            failed = self.voice
            piano = self.factory()
            self.voice = Voice()
            if self.on_fallback:
                self.on_fallback(failed,str(exc))
            return piano

    def warm(self, initial=None):
        if self.worker is None:
            self.worker = Thread(target=self._loop,args=(initial,),name='piano',daemon=True)
            self.worker.start()

    def prepare(self):
        """Speculative only. A missing output device must not interrupt reading."""
        self.warm()
        self.queue.put(('prepare',None))

    def _retire(self, piano):
        # Releasing a WASAPI driver can block. Never hold up the next note or
        # let a burst of voice switches accumulate unbounded live synthesizers.
        if self.retiring:self.retiring.join()
        self.retiring = Thread(target=piano.close,name='piano-release',daemon=True)
        self.retiring.start()

    def adopt(self, piano):
        """Transfer an already prepared, silent synth to the audio thread."""
        self.request = None
        self.preview_id+=1
        if self.worker is None:
            self.voice = piano.voice
            self.warm(piano)
        else:
            self.queue.put(('adopt',piano))

    def play(self,line,pos,speed=1.):
        if not isfinite(speed) or speed<=0:raise ValueError('播放速度必须为正数。')
        if not isfinite(pos):raise ValueError('播放位置无效。')
        self.warm()
        self.preview_id+=1
        self.request = Run(line,min(line.duration,max(0.,pos)),speed)
        self.queue.put(('start',self.request))
        return self.request

    def retime(self,run,speed):
        if not isfinite(speed) or speed<=0:raise ValueError('播放速度必须为正数。')
        if run is self.request and run is not None:
            self.queue.put(('rate',(run,speed)))

    def pause(self):
        self.request = None
        if self.worker:self.queue.put(('pause',None))

    def preview(self, pitches, duration=.35, velocity=82):
        keys = tuple(dict.fromkeys(k for k in pitches if k is not None and 0<=k<=127))
        if keys:
            self.warm()
            levels = velocity if isinstance(velocity,dict) else dict.fromkeys(keys,velocity)
            self.preview_id+=1
            self.queue.put(('preview',(self.preview_id,(keys,duration,levels))))

    def preview_sequence(self, line):
        self.warm()
        self.preview_id+=1
        self.queue.put(('pattern',(self.preview_id,line)))

    def release(self):
        if self.worker:self.queue.put(('lift',None))

    def stop(self):
        self.request = None
        self.preview_id+=1
        if self.worker:self.queue.put(('stop',None))

    def close(self):
        self.request = None
        self.preview_id+=1
        if self.worker:
            self.queue.put(('close',None))
            self.worker.join()
            if self.retiring:self.retiring.join()

    def _wait(self, timeout):
        # On Windows, a Condition timeout can overshoot by a whole scheduler
        # tick (~16 ms). Python 3.11 sleep uses a high-resolution waitable
        # timer. Keep long waits interruptible and the last sleep under 8 ms.
        if sys.platform!='win32' or timeout is None or timeout<=0:
            return self.queue.get(timeout=timeout)
        deadline=monotonic()+timeout
        if timeout>.016:
            try:return self.queue.get(timeout=timeout-.016)
            except Empty:pass
        while self.queue.empty():
            remaining=deadline-monotonic()
            if remaining<=0:raise Empty
            sleep(min(.008,remaining))
        return self.queue.get_nowait()

    def _loop(self, piano):
        from playback_clock import ScheduledRun,SilentStart
        try:
            run = None
            scheduled = None
            refill = 0.
            next_notice = 0.
            pattern = None
            step = -1
            playing,preview = set(),()
            pedal = False
            release = earliest = None
            idle_since = None
            index = -1
            while True:
                timeout = None if release is None else max(0.,release-monotonic())
                if pattern:
                    timeout=max(0.,pattern.line.times[step+1]-pattern.position())
                if run:
                    wait = (max(0.,refill-monotonic()) if scheduled else
                            max(0.,(run.line.times[index+1]-run.position())/run.speed))
                    timeout = wait if timeout is None else min(wait,timeout)
                # Release sound samples and the audio callback when there is
                # no pending note or preview. Then block until the next command.
                idle = piano is not None and run is None and pattern is None and release is None
                if idle:
                    if idle_since is None:idle_since=monotonic()
                    wait = self.IDLE_RELEASE
                    if getattr(piano,'driver',None) and hasattr(piano,'disconnect'):
                        wait = min(wait,self.DEVICE_RELEASE)
                    timeout=max(0.,idle_since+wait-monotonic())
                try:
                    cmd,arg = self._wait(timeout) if run or pattern else self.queue.get(timeout=timeout)
                    idle_since=None
                except Empty:
                    if idle:
                        if wait < self.IDLE_RELEASE:
                            piano.disconnect()
                            continue
                        piano.close()
                        piano=None
                        idle_since=None
                        continue
                    cmd,arg = 'tick',None
                if cmd=='close':break
                try:
                    if cmd=='prepare':
                        if run or pattern or preview:continue
                        try:
                            if piano is None:piano=self._open()
                            piano.connect()
                        except Exception:
                            # Do not hand a half-initialized device to the first play.
                            if piano:piano.close()
                            piano=None
                        continue
                    if cmd=='adopt':
                        if piano and piano is not arg:
                            piano.silence(0)
                            piano.silence(1)
                            self._retire(piano)
                        piano = arg
                        self.voice = piano.voice
                        run,playing,index = None,set(),-1
                        scheduled=None
                        pedal=False
                        pattern = None
                        release,preview = None,()
                        continue
                    if cmd in ('start','pause','stop'):
                        if cmd=='start' and self.request is not arg:continue
                        if piano:piano.silence(0)
                        pedal = False
                        run,playing,index = None,set(),-1
                        scheduled=None
                        if cmd!='pause':
                            if piano:piano.silence(1)
                            release,preview = None,()
                            pattern = None
                    if cmd=='rate':
                        target,speed=arg
                        if run is not target or self.request is not run:continue
                        if run.speed==speed:continue
                        if scheduled:scheduled.retime(speed)
                        run.change_rate(speed)
                    if cmd in ('preview','pattern'):
                        preview_id,arg=arg
                        if preview_id!=self.preview_id:continue
                    if cmd in ('start','preview','pattern'):
                        if not piano:piano = self._open()
                        piano.connect()
                        if cmd!='start' and preview_id!=self.preview_id:continue
                        if cmd=='start':
                            if self.request is not arg:continue
                            if (self.on_notice and type(piano) is Piano and piano.driver
                                    and monotonic()>=next_notice):
                                from audio_output import mixer_warning
                                message=mixer_warning()
                                next_notice=monotonic()+1.
                                if self.request is not arg:continue
                                if message:self.on_notice(arg,message)
                            run = arg
                            # A seek reconstructs just the keys held at its target.
                            if getattr(piano,'clock',None) is not None:
                                scheduled=ScheduledRun(piano.clock,run)
                                run.origin=monotonic()+scheduled.LEAD_MS/1000.
                            else:
                                index = run.line.frame_index(run.offset)-1
                                run.origin = monotonic()
                        elif cmd=='pattern':
                            for key in preview:piano.lift(1,key)
                            preview,release,step = set(),None,-1
                            pattern = Run(arg,0.,1.,monotonic())
                        else:
                            pattern = None
                            for key in preview:piano.lift(1,key)
                            keys,duration,levels = arg
                            for key in keys:piano.press(1,key,levels[key])
                            preview = keys
                            now = monotonic()
                            earliest,release = now+.13,now+duration
                    if cmd=='lift' and pattern:
                        pattern = None
                        for key in preview:piano.lift(1,key)
                        preview = ()
                    if cmd=='lift' and preview:release = min(release,earliest)
                    if pattern:
                        last=pattern.line.frame_index(pattern.position())
                        for i in range(step+1,last+1):
                            frame=pattern.line.frames[i]
                            active=set(frame.active)
                            for k in (preview-active)|(preview & frame.attacks):piano.lift(1,k)
                            for k in frame.attacks:piano.press(1,k,frame.active[k])
                            step,preview=i,active
                        if step==len(pattern.line.times)-1:
                            pattern=None
                    if release is not None and monotonic()>=release:
                        for key in preview:piano.lift(1,key)
                        release,preview = None,()
                    if scheduled and self.request is run:
                        delay=scheduled.fill(play_frame)
                        if delay<=0:
                            scheduled=run=None
                        else:
                            refill=monotonic()+max(.005,delay)
                    elif run and not scheduled:
                        last = run.line.frame_index(run.position())
                        # Windows can wake us after several close MIDI attacks.
                        # Do not silently coalesce repeated strikes of one key.
                        for i in range(index+1,last+1):
                            if self.request is not run:break
                            frame = run.frame(i)
                            playing,pedal=play_frame(piano,playing,pedal,frame)
                            index=i
                        if index==len(run.line.times)-1:
                            run = None
                except Exception as ex:
                    owner=arg if cmd=='start' else run
                    if piano:piano.close()
                    scheduled = None
                    piano,run,release,preview,playing,pattern = None,None,None,(),set(),None
                    if owner and self.request is not owner:continue
                    if isinstance(ex,SilentStart) and owner and not owner.retried:
                        # Retry a silent first attack with a fresh synth, not
                        # just a new audio stream. Skip any introductory rests.
                        owner.retry_from(ex.position)
                        self.queue.put(('start',owner))
                        continue
                    if owner:owner.error=str(ex)
                    if cmd in ('preview','pattern') and preview_id!=self.preview_id and not owner:continue
                    self.on_error(str(ex))
        finally:
            if piano:piano.close()
