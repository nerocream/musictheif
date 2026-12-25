"""Write performance information into separate, still-editable notation and MIDI."""
from bisect import bisect_right
from collections import Counter,defaultdict,deque
import xml.etree.ElementTree as ET

import mido
import numpy as np

MAJOR = ('Cb','Gb','Db','Ab','Eb','Bb','F','C','G','D','A','E','B','F#','C#')
MINOR = ('Abm','Ebm','Bbm','Fm','Cm','Gm','Dm','Am','Em','Bm','F#m','C#m','G#m','D#m','A#m')


def phrasing(score, clock):
    speeds = np.array([60*b.length/(clock.time(b.start+b.length)-clock.time(b.start))
                       for b in score.bars])
    display = {0:'bpm'}
    opening = 1 if score.bars[0].node.get('implicit')=='yes' else 0
    baseline = target = np.median(speeds[opening:opening+2]) if opening<len(speeds) else speeds[0]
    changing = ''
    for i in range(1,len(speeds)):
        before = np.median(speeds[max(0,i-3):i])
        window = speeds[i:i+3]
        level = np.median(window)
        ahead = speeds[i:i+4]
        if changing:
            if abs(level/baseline-1)<.035 and abs(speeds[i]/baseline-1)<.055:
                display[i] = 'a tempo'
                changing,target = '',baseline
            elif (i-max(display)>=3 and len(window)>=2 and np.ptp(window)/level<.04
                  and abs(level/target-1)>.085):
                display[i] = 'bpm'
                changing,baseline,target = '',level,level
            continue
        if i-max(display)<2 and max(display)>0:
            continue
        if (len(window)>=2 and abs(level/target-1)>.065 and
                np.all(abs(window/target-1)>.045) and np.ptp(window)/level<.06):
            if abs(level/baseline-1)<.035:
                display[i] = 'a tempo'
            else:
                display[i] = 'bpm'
            target = level
        elif len(ahead)>=2 and abs(ahead[-1]/before-1)>.075:
            sign = np.sign(ahead[-1]-before)
            steps = np.diff(np.r_[before,ahead])*sign
            if (sign*(speeds[i]/before-1)>.009 and
                    np.all(steps>-.012*before) and np.count_nonzero(steps>.015*before)>=2
                    and max(steps)<abs(ahead[-1]-before)*.75):
                changing = 'rit.' if sign<0 else 'accel.'
                baseline = before
                display[i] = changing
    return speeds,display


def _direction(label,bpm):
    node = ET.Element('direction',{'placement':'above'})
    dt = ET.SubElement(node,'direction-type')
    if label=='bpm':
        mm = ET.SubElement(dt,'metronome')
        ET.SubElement(mm,'beat-unit').text = 'quarter'
        ET.SubElement(mm,'per-minute').text = str(round(bpm))
    else:
        words = ET.SubElement(dt,'words')
        if label:
            words.set('font-style','italic')
            words.text = label
    ET.SubElement(node,'staff').text = '1'
    ET.SubElement(node,'sound',tempo=f'{bpm:.5f}'.rstrip('0').rstrip('.'))
    node.tail = '\n'
    return node


def _holds(score,clock):
    results = []
    for a,b,extra in clock.pauses:
        notes = [n for n in score.attacks if abs(n.quarter-a)<1e-6 and n.event]
        if not notes:
            continue
        sustained = [n for n in notes if n.event['offset_s'] >= clock.time(b)-.16]
        if sustained:
            note = max(sustained,key=lambda n:n.pitch)
            mark = note.element.find('notations')
            if mark is None:
                mark = ET.SubElement(note.element,'notations')
            hold=mark.find('fermata')
            if hold is None:
                hold=ET.SubElement(mark,'fermata',type='upright')
            if 'id' not in hold.attrib:
                hold.set('id','shipu-measured-'+str(note.index))
        results.append(dict(bar=notes[0].bar.number,q=a,extra_s=round(extra,3),
                            kind='fermata' if sustained else 'breath'))
    return results


def _octave_positions(bar):
    """Put an ottava boundary on its own cursor, even inside another voice.

    Some importers apply an octave shift from the current note despite
    drawing its line at the offset. Move only the direction, never a note.
    """
    if bar.node.find('direction/direction-type/octave-shift') is None:return
    cursor=0
    for e in list(bar.node):
        if e.tag in ('note','forward','backup') and e.find('chord') is None:
            cursor+=int(e.findtext('duration','0'))*(-1 if e.tag=='backup' else 1)
        elif e.tag=='direction' and e.find('direction-type/octave-shift') is not None:
            off=e.find('offset')
            if off is None or not (off.text or '').strip().lstrip('+-').isdigit():continue
            amount=int(off.text)
            if not amount or not 0<=cursor+amount<=round(bar.length*bar.divisions):continue
            forward,back=ET.Element('forward'),ET.Element('backup')
            for step in (forward,back):
                ET.SubElement(step,'duration').text=str(abs(amount))
            e.remove(off)
            index=list(bar.node).index(e)
            bar.node[index:index+1]=[forward,e,back] if amount>0 else [back,e,forward]


def annotate(score,clock):
    speeds,labels = phrasing(score,clock)
    points, bars = [], []
    bpms = clock.bpm
    for i,b in enumerate(score.bars):
        _octave_positions(b)
        for d in b.node.findall('direction'):
            text = (d.findtext('direction-type/words') or '').strip()
            if (d.find('sound[@tempo]') is not None or d.find('direction-type/metronome') is not None
                    or text in ('rit.','a tempo','accel.')):
                b.node.remove(d)
        start = next((k for k,n in enumerate(b.node) if n.tag in ('direction','note','forward','backup')),
                     len(b.node))
        shown = labels.get(i,'')
        bars.append(dict(bar=b.number,q=round(b.start,6),length=round(b.length,6),
                         start_s=round(float(clock.time(b.start)),5),bpm=round(float(speeds[i]),2),
                         label=shown,meter='%d/%d'%b.meter,fifths=b.fifths))
        j = max(0,int(clock.q.searchsorted(b.start-1e-7)))
        limit = int(clock.q.searchsorted(b.start+b.length-1e-7))
        slots = {}
        for k in range(j,min(len(bpms),limit)):
            q = float(clock.q[k])
            offset = round((q-b.start)*b.divisions)
            label = shown if abs(q-b.start)<1e-6 else ''
            bpm = round(float(bpms[k]),5)
            if points and not label and abs(points[-1]['bpm']-bpm)<.00001:
                continue
            points.append(dict(q=round(q,8),bpm=bpm,bar=b.number,label=label))
            if 0<=offset<round(b.length*b.divisions):
                slots.setdefault(offset,(label,bpm))
        # A dedicated cursor pass preserves several changes inside one beat or
        # bar in MuseScore, which coalesces directions sharing a cursor and offset.
        cursor = 0
        for offset,(label,bpm) in sorted(slots.items()):
            if offset>cursor:
                step = ET.Element('forward')
                ET.SubElement(step,'duration').text = str(offset-cursor)
                b.node.insert(start,step)
                cursor = offset
                start += 1
            b.node.insert(start,_direction(label,bpm))
            start += 1
        if cursor:
            rewind = ET.Element('backup')
            ET.SubElement(rewind,'duration').text = str(cursor)
            b.node.insert(start,rewind)
        for n in b.attacks:
            if n.event:
                n.element.set('dynamics',str(round(n.event['velocity']*100/90,2)))
    return dict(bars=bars,tempo=points,holds=_holds(score,clock))


def _track(rows, end):
    track = mido.MidiTrack()
    last = 0
    for tick,order,m in sorted(rows,key=lambda v:v[:2]):
        track.append(m.copy(time=int(tick-last)))
        last = tick
    track.append(mido.MetaMessage('end_of_track',time=int(max(0,end-last))))
    return track


def _ornament_layout(score,parts,ticks):
    """Allow local grace/slide timing, never an unrelated shift of the score."""
    if score.tree.find('.//grace') is None:
        return False
    starts=[round(b.start*ticks) for b in score.bars]
    decorated={i for i,b in enumerate(score.bars) if b.node.find('.//grace') is not None
               or b.node.find('.//glissando') is not None}
    written=Counter((round(n.quarter*ticks),n.pitch) for n in score.attacks)
    played=Counter((t,m.note) for rows in parts for t,_,m in rows
                   if m.type=='note_on' and m.velocity)
    extra=played-written
    # A change of staff at the same pitch and time is harmless here. Only
    # short timing offsets within a decorated measure can explain a mismatch.
    for tick,key in (written-played).elements():
        bar=bisect_right(starts,tick)-1
        if bar not in decorated:
            return False
        near=min((at for (at,k),count in extra.items() if count and k==key
                  and abs(at-tick)<=ticks/4 and bisect_right(starts,at)-1==bar),
                 key=lambda at:abs(at-tick),default=None)
        if near is None:
            return False
        extra[near,key]-=1
    return all(bisect_right(starts,t)-1 in decorated and t<round(score.end*ticks)
               for (t,_),count in extra.items() if count)


def _measured_graces(score, clock):
    """Recover only a printed grace with its own unique, unused performance ID."""
    if score.tree.find('.//grace') is None:
        return []
    from fingering.mapping import pitch
    unused = defaultdict(list)
    for event in score.audio:
        if event['input_id'] not in score.by_id:
            unused[event['midi']].append(event)
    matches = defaultdict(list)
    for bar in score.bars:
        cursor = 0
        for elem in bar.node:
            if elem.tag not in ('note','backup','forward'):
                continue
            if elem.find('grace') is not None and elem.find('pitch') is not None:
                at = float(clock.time(bar.start + cursor/bar.divisions))
                near = [item for item in unused[pitch(elem)] if -.24 < item['onset_s']-at < .08]
                if len(near) == 1:
                    event = near[0]
                    matches[event['input_id']].append((int(elem.findtext('staff','1')),event))
            if elem.find('chord') is None:
                cursor += int(elem.findtext('duration','0'))*(-1 if elem.tag=='backup' else 1)
    return [items[0] for items in matches.values() if len(items)==1]


def expressive_midi(original,dest,performance,score,clock,keys,*,force_layout=False,ending=None,runs=None):
    """Preserve DuET's quantized attacks, tie durations, grace notes and voice tracks."""
    mid = mido.MidiFile(str(original))
    ticks = mid.ticks_per_beat
    quant = lambda x:max(0,round(float(x)*ticks))
    expected = defaultdict(deque)
    for n in score.attacks:
        if n.event:
            expected[(n.staff,quant(n.quarter),n.pitch)].append(n.event)
    parts = [[] for _ in mid.tracks]
    if mid.type!=1 or len(parts)<2:
        raise ValueError('制谱 MIDI 轨道格式异常。')
    end = quant(score.end)
    velocities = 0
    attacks = 0
    for staff,track in enumerate(mid.tracks):
        tick = 0
        for i,m in enumerate(track):
            tick += m.time
            if m.type in ('set_tempo','key_signature','time_signature','end_of_track'):
                continue
            if m.type=='control_change' and m.control==64:
                continue
            if m.type=='note_on' and m.velocity>0:
                attacks += 1
                matches = expected.get((staff,tick,m.note))
                if matches:
                    m = m.copy(velocity=max(1,min(127,int(matches.popleft()['velocity']))))
                    velocities += 1
            parts[staff].append((tick,i,m))
            end = max(end,tick)
    source = 'aligned'
    # DuET's raw MIDI precedes cross-staff moves and grid repairs. In those cases
    # regenerate attacks from the final XML, joining continuations exactly once.
    # One grace symbol used to suppress *all* timing corrections, including a
    # displaced pickup many measures away. Keep only compatible ornament timing.
    mismatch=velocities!=attacks or attacks!=len(score.attacks)
    if force_layout and not mismatch and not runs and any(b==score.end for _,b,_ in getattr(clock,'pauses',())):
        from .ending import roll_only
        force_layout=not roll_only(score,parts,ticks)
    if force_layout or runs or (mismatch and not _ornament_layout(score,parts,ticks)):
        from .strikes import offset
        source = 'engraved'
        for i,part in enumerate(parts):
            parts[i] = [(tick,j,m) for tick,j,m in part if m.type not in ('note_on','note_off')]
        velocities = 0
        attacks = len(score.attacks)
        for n in score.attacks:
            staff = min(max(1,n.staff),len(parts)-1)
            tick = quant(n.quarter+offset(n.element)/n.bar.divisions) if n.element.get('attack') else quant(n.quarter)
            off = max(tick+1,quant(n.quarter+n.length))
            if runs and n.uid in runs:
                route=runs[n.uid]
                span=off-tick
                if span<len(route)-1:raise ValueError('MIDI 分辨率不足以保留实测滑奏。')
                times=[tick]
                for k,(t,_,_) in enumerate(route[1:],1):
                    times.append(min(off-len(route)+k+1,max(times[-1]+1,tick+round(t*span))))
                for k,(_,pitch,v) in enumerate(route[1:-1],1):
                    parts[staff].append((times[k],2,mido.Message('note_on',note=pitch,velocity=v)))
                    parts[staff].append((times[k+1],1,mido.Message('note_off',note=pitch,velocity=0)))
                    attacks+=1
                    velocities+=1
                off=times[1]
            velocity = int(n.event['velocity']) if n.event else 64
            velocities += int(bool(n.event))
            parts[staff].append((tick,2,mido.Message('note_on',note=n.pitch,velocity=max(1,min(127,velocity)))))
            parts[staff].append((off,1,mido.Message('note_off',note=n.pitch,velocity=0)))
        end = quant(score.end)
    # The layout check counts ordinary attacks. It can pass even if DuET
    # printed a grace but omitted it from its listening MIDI. Restore only a
    # verified performance event and never double a grace already performed.
    graces=_measured_graces(score,clock)
    transferred=0
    if graces:
        played=Counter(m.note for part in parts for _,_,m in part if m.type=='note_on' and m.velocity)
        written=Counter(n.pitch for n in score.attacks)
        for staff,event in graces:
            pitch=event['midi']
            if source=='aligned' and played[pitch]!=written[pitch]:continue
            at,off = clock.quarter([event['onset_s'],event['offset_s']])
            tick = quant(at)
            if tick>=end or off<=at:continue
            if source=='aligned':
                # A timing conflict with an already played unison is ambiguous.
                edges=sorted((t,int(m.type=='note_on' and m.velocity>0)) for part in parts
                             for t,_,m in part if m.type in ('note_on','note_off') and m.note==pitch)
                if (sum(1 if on else -1 for t,on in edges if t<tick or (t==tick and not on))
                        or any(tick<=t<max(tick+1,quant(off)) and on for t,on in edges)):continue
            track = parts[min(max(1,staff),len(parts)-1)]
            track.append((tick,2,mido.Message('note_on',note=event['midi'],velocity=event['velocity'])))
            track.append((min(end,max(tick+1,quant(off))),1,
                          mido.Message('note_off',note=event['midi'],velocity=0)))
            attacks += 1
            velocities += 1
            transferred+=1
    last = None
    for b in score.bars:
        if b.meter!=last:
            num,den = last = b.meter
            parts[0].append((quant(b.start),-3,mido.MetaMessage('time_signature',numerator=num,denominator=den)))
    for key in keys:
        parts[0].append((quant(key['q']),-2,mido.MetaMessage('key_signature',key=key['name'])))
    tempo_by_tick = {quant(q):max(1,min(16777215,round(6e7/value)))
                     for q,value in zip(clock.q,clock.bpm)}
    last = None
    for at,us in sorted(tempo_by_tick.items()):
        if us!=last:
            parts[0].append((at,-1,mido.MetaMessage('set_tempo',tempo=us)))
            last = us
    if ending:
        stop = quant(score.end)
        later = stop+quant(ending['extra_q'])
        rows = [(group,j) for group in parts for j,(t,_,m) in enumerate(group)
                if t==stop and (m.type=='note_off' or m.type=='note_on' and not m.velocity)]
        if len(rows)==ending['keys']:
            for group,j in rows:
                _,order,msg = group[j]
                group[j] = (later,order,msg)
            end = max(end,later)
    now = 0.
    controls = []
    for m in performance:
        now += m.time
        if m.type=='control_change' and m.control==64:
            controls.append((now,m))
    cc = 0
    channels = sorted({m.channel for part in parts for _,_,m in part if m.type=='note_on'})
    for (time,m),q in zip(controls,clock.quarter([t for t,_ in controls])):
        at = min(end,quant(q))
        for channel in channels:
            parts[1].append((at,cc-2*len(controls)-1,m.copy(channel=channel)))
        cc += 1
    mid.tracks = [_track(track,end) for track in parts]
    mid.save(str(dest))
    return dict(source=source,velocity_mapped=velocities,attacks=attacks,cc64=cc*len(channels),
                measured_graces=transferred,
                tempo_events=sum(m.type=='set_tempo' for m in mid.tracks[0]))
