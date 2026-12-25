"""Realize explicit MusicXML piano ornaments in the in-memory playback timeline.

No written notes, measure lengths, or edit identities are changed. A stroke is
(start seconds, end seconds, MIDI key, velocity). All times use the score clock.
"""
from bisect import bisect_right
from collections import defaultdict
from math import isfinite

_STEPS = 'CDEFGAB'
_NATURAL = (0, 2, 4, 5, 7, 9, 11)
_ACCIDENTALS = {'flat-flat':-2, 'double-flat':-2, 'flat':-1, 'natural-flat':-1,
                'natural':0, 'sharp':1, 'natural-sharp':1, 'sharp-sharp':2, 'double-sharp':2}
_FLAGS = {'eighth':1, '16th':2, '32nd':3, '64th':4, '128th':5, '256th':6}


def _number(value, default):
    try:
        n = float(value)
        return n if isfinite(n) else default
    except (ValueError, TypeError, OverflowError):
        return default


def _neighbor(n, direction, ctx, memory, marks, interval=None):
    if interval in ('whole','half','unison'):
        return n.midi + direction*{'whole':2, 'half':1, 'unison':0}[interval]
    from scoreedit import key_alter
    step = n.elem.findtext('pitch/step')
    octave = int(n.elem.findtext('pitch/octave'))
    shift, pos = divmod(_STEPS.index(step) + direction, 7)
    octave += shift
    name = _STEPS[pos]
    fifths = ctx.fifths
    spec = ctx.attributes.find(f"key[@number='{n.staff}']/fifths")
    if spec is not None:
        fifths = int(spec.text)
    alter = memory.get((n.staff,name,octave),key_alter(fifths,name))
    if direction in marks:
        alter = _ACCIDENTALS[marks[direction]]
    return 12*(octave+1) + _NATURAL[pos] + alter


def _articulate(a, z, pitch, velocity, repeated=False, last=False):
    # Give repeated keys a short release, bounded even at practice tempos.
    gap = 0 if last else min(.016 if repeated else .010, (z-a)*(.16 if repeated else .09))
    return (round(a,7), round(z-gap,7), pitch, velocity)


def _trill(n, tone, ctx, memory, options, marks, wave):
    start, end, key, velocity = tone
    span = end - start
    if span < .057:
        return []
    first = options.get('start-note','upper' if wave else 'main')
    step = options.get('trill-step')
    high = _neighbor(n,1,ctx,memory,marks,step)
    turn = options.get('two-note-turn','none')
    ending = turn in ('half','whole')
    # For a bare symbol choose a playable subdivision of the local beat. A
    # written stroke count takes precedence. Short notes need time to release.
    beat = ctx.elapsed(n.start+ctx.divisions)-ctx.elapsed(n.start)
    interval = min(.11,max(.066,beat/6))
    count = max(3,round(span/interval))
    if not wave and first=='main' and count%2==0:
        count += 1 if count*interval<span else -1
    count = round(_number(options.get('beats'),count))
    count = min(count, int(span/.018), 4096)
    if count<2:
        return []
    if ending and (count+2)*.018>span:
        ending=False
    pitches = [high if (j+(first=='upper'))%2 else key for j in range(count)]
    if first=='below':
        pitches = [_neighbor(n,-1,ctx,memory,marks)] + [key if j%2 else high for j in range(1,count)]
    if ending:
        pitches.extend((_neighbor(n,-1,ctx,memory,marks,turn),key))
    if any(p<0 or p>127 for p in pitches):
        return []
    size = len(pitches)
    edges = [j/size for j in range(size+1)]
    if options.get('accelerate')=='yes':
        edges = [u*(1.30-.30*u) for u in edges]
    if 'second-beat' in options or 'last-beat' in options:
        second = _number(options.get('second-beat'),100*edges[1])/100
        last = _number(options.get('last-beat'),100*edges[count-1])/100
        if count==2:
            special = [0.,second]+edges[count:]
        else:
            first_u, last_u = edges[1], edges[count-1]
            special = [0.]+[second+(last-second)*(u-first_u)/(last_u-first_u)
                            for u in edges[1:count]]+edges[count:]
        if all((b-a)*span>=.012 for a,b in zip(special,special[1:])):
            edges=special
    strokes=[]
    for j,pitch in enumerate(pitches):
        v = velocity if j==0 or pitch==key else max(1,round(velocity*.92))
        strokes.append(_articulate(start+span*edges[j],start+span*edges[j+1],
                                    pitch,v,high==key,j==size-1))
    return strokes


def _parts(notes, tones, contexts, strokes, free, double=False):
    """Place measured slashes in musical time, including mid-note tempo changes."""
    first = notes[0]
    a = tones[first.uid][0]
    z = tones[notes[-1].uid][1]
    if z-a < .04:
        return []
    if free:
        count = max(2,round((z-a)*13))
    else:
        flags = _FLAGS.get(first.elem.findtext('type'),0)
        length = sum(n.length/contexts[n.bar].divisions for n in notes)
        # In a paired tremolo each MusicXML duration is already halved.
        count = round(length*2**(strokes+flags))
    count=min(count,4096,int((z-a)/.015))
    if double:
        count -= count%2
    if count<2:
        return []
    if free:
        return [a+(z-a)*j/count for j in range(count)]+[z]
    # Integrate the original beat grid, so tempo changes and ties don't
    # restart a measured tremolo or turn it into fixed wall-clock intervals.
    edges=[]
    ticks=[0.]
    for n in notes:
        ticks.append(ticks[-1]+n.length/contexts[n.bar].divisions)
    for j in range(count):
        q=ticks[-1]*j/count
        i=bisect_right(ticks,q)-1
        n=notes[i]
        ctx=contexts[n.bar]
        edges.append(ctx.seconds+ctx.elapsed(n.start+(q-ticks[i])*ctx.divisions))
    edges.append(z)
    if any(b-a<.008 for a,b in zip(edges,edges[1:])):
        return []
    return edges


def _tremolos(groups, marks, tones, contexts, rendered, partners, chains):
    pending={}
    for n, mark in marks:
        kind=mark.get('type','single')
        group=groups[n.anchor]
        voice=n.staff,n.voice
        if kind=='start':
            pending[voice]=(group,mark)
            continue
        if kind=='stop':
            if voice not in pending:
                continue
            earlier,opening=pending.pop(voice)
            if abs(tones[earlier[0].uid][1]-tones[group[0].uid][0])>.001:
                continue
            halves=[earlier,group]
            mark=opening
        elif kind in ('single','unmeasured'):
            halves=[group]
        else:
            continue
        if any(x.uid in rendered or x.tied_in or not x.length or x.length!=g[0].length
               or x.elem.find('notations/glissando') is not None
               or abs(tones[x.uid][1]-tones[g[0].uid][1])>.001
               for g in halves for x in g):
            continue
        if len(halves)==2 and any(x.tied_out for g in halves for x in g):
            continue
        count=_number(mark.text,0 if kind=='unmeasured' else -1)
        if not 0<=count<=8 or count!=int(count):
            continue
        parts=[g[0] for g in halves] if len(halves)==2 else chains[id(tones[n.uid])]
        edges=_parts(parts,tones,contexts,int(count),
                     count==0 or kind=='unmeasured',len(halves)==2)
        if not edges:
            continue
        if len(halves)==2:
            for first,other in (halves,halves[::-1]):
                for i,x in enumerate(first):
                    partners[x.uid]=other[min(i,len(other)-1)].uid
        for j,(a,b) in enumerate(zip(edges,edges[1:])):
            for x in halves[j%len(halves)]:
                rendered.setdefault(x.uid,[]).append(
                    _articulate(a,b,x.midi,tones[x.uid][3],len(halves)==1,j==len(edges)-2))


def _written_out(notes,tones):
    """Some exporters put a decorative line over all the recorded strikes."""
    if len(notes)<4 or any(n.uid not in tones or n.tied_in or n.tied_out for n in notes):
        return False
    a,b=notes[0].midi,notes[1].midi
    return (1<=abs(a-b)<=2
            and all(n.midi==(a,b)[i%2] for i,n in enumerate(notes))
            and all(.018<=tones[y.uid][0]-tones[x.uid][0]<=.155
                    and abs(tones[y.uid][0]-tones[x.uid][1])<.001
                    for x,y in zip(notes,notes[1:])))


def _paired_lines(score,tones):
    pending={}
    paired=set()
    written=set()
    streams=defaultdict(list)
    for items in score.by_bar:
        for n in sorted(items,key=lambda x:x.start):
            stream=streams[n.staff,n.voice]
            stream.append(n)
            for mark in n.elem.iterfind('notations/ornaments/wavy-line'):
                key=n.staff,n.voice,mark.get('number','1')
                if mark.get('type')=='start':
                    pending[key]=mark,len(stream)-1
                elif mark.get('type')=='stop' and key in pending:
                    opening,index=pending.pop(key)
                    if _written_out(stream[index:],tones):
                        written.add(opening)
                    else:
                        paired.add(opening)
    return paired,written


def realize(score, contexts, tones, sounds, partners):
    """Return per-written-note strokes. Only explicitly marked parts are replaced."""
    rendered={}
    groups=defaultdict(list)
    chains=defaultdict(list)
    paired,written=_paired_lines(score,tones)
    tremolos=[]
    waves={}
    marked_chords=set()
    for ctx,items in zip(contexts,score.by_bar):
        memory={}
        for n in sorted(items,key=lambda x:x.start):
            if n.uid not in tones:
                for mark in n.elem.iterfind("notations/ornaments/wavy-line[@type='stop']"):
                    waves.pop(((n.staff,n.voice),mark.get('number','1')),None)
                continue
            chains[id(tones[n.uid])].append(n)
            groups[n.anchor].append(n)
            parts=n.elem.findall('notations/ornaments')
            trill=next((el for p in parts for el in p if el.tag=='trill-mark'),None)
            line=next((el for p in parts for el in p if el.tag=='wavy-line' and el.get('type')=='start'),None)
            voice=n.staff,n.voice
            start=trill is not None or line is not None
            if line in written:
                spec=None
            elif start:
                options=dict(line.attrib) if line is not None else {}
                if trill is not None:options.update(trill.attrib)
                marks={-1 if el.get('placement')=='below' else 1:el.text
                       for p in parts for el in p if el.tag=='accidental-mark'}
                # With an explicit trill-mark, the wavy line extends the
                # gesture, it does not create a second trill on the same key.
                spec=options,marks,trill is None
                if line in paired:
                    waves[voice,line.get('number','1')]=(n.midi,spec)
            else:
                spec=next((s for (v,num),(key,s) in waves.items() if v==voice and key==n.midi),None)
            if spec and n.length and not n.tied_in and n.elem.find('notations/glissando') is None:
                try:
                    hits=_trill(n,tones[n.uid],ctx,memory,*spec)
                    if hits:rendered[n.uid]=hits
                except (KeyError,TypeError,ValueError,OverflowError):
                    pass  # Unsupported accidentals must not take down the player.
            for p in parts:
                for el in p:
                    if el.tag=='tremolo' and n.anchor not in marked_chords:
                        marked_chords.add(n.anchor)
                        tremolos.append((n,el))
                    if el.tag=='wavy-line' and el.get('type')=='stop':
                        waves.pop((voice,el.get('number','1')),None)
            if not n.tied_in:
                step=n.elem.findtext('pitch/step')
                octave=int(n.elem.findtext('pitch/octave'))
                memory[n.staff,step,octave]=round(_number(n.elem.findtext('pitch/alter'),0))
    _tremolos(groups,tremolos,tones,contexts,rendered,partners,chains)
    if rendered:
        replaced={id(tones[k]) for k in rendered}
        sounds[:]=[row for row in sounds if id(row) not in replaced]
        sounds.extend(row for rows in rendered.values() for row in rows)
    return rendered
