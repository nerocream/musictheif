"""Performance marks on a printed piano part. Use only events present in the score."""
from collections import defaultdict
from math import isfinite


def _action(element):
    mark = element.find('direction-type/pedal')
    if mark is not None:
        return {'start': 'on', 'resume': 'on', 'change': 'change',
                'discontinue': 'off', 'stop': 'off'}.get(mark.get('type'))
    sound = element if element.tag == 'sound' else element.find('sound')
    if sound is not None and 'damper-pedal' in sound.attrib:
        value = sound.get('damper-pedal')
        if value in ('yes','no'):
            return 'on' if value == 'yes' else 'off'
        try:
            return 'on' if float(value) >= 50 else 'off'
        except ValueError:
            pass


def sustain(score, contexts, duration):
    """Timed CC64 edges, including changes inside a note or simultaneous voices."""
    actions = defaultdict(set)
    for ctx, m in zip(contexts, score.bars):
        cursor = 0
        for item in m:
            if item.tag in ('forward','backup','note') and item.find('chord') is None:
                cursor += int(item.findtext('duration', '0')) * (-1 if item.tag == 'backup' else 1)
            elif item.tag in ('direction', 'sound'):
                kind = _action(item)
                if not kind:
                    continue
                offset = item.find('offset')
                tick = cursor
                if offset is not None and offset.get('sound') != 'no':
                    try:
                        tick += float(offset.text or 0)
                    except ValueError:
                        continue
                if isfinite(tick):
                    elapsed = ctx.elapsed(tick) if tick >= 0 else tick * ctx.clock[0][2]
                    when = round(ctx.seconds + elapsed, 7)
                    if 0 <= when <= duration:
                        actions[when].add(kind)
    down = None
    intervals = []
    for t, kinds in sorted(actions.items()):
        if down is not None and ('off' in kinds or 'change' in kinds):
            if t > down:
                intervals.append((down,t))
            down = None
        if down is None and ('on' in kinds or 'change' in kinds):
            down = t
    # Do not latch on a missing release or a truncated page.
    edges = defaultdict(list)
    for a,b in intervals:
        edges[a].append(True)
        edges[b].append(False)
    return edges


def rolls(score, tones, starts, reserved, contexts=None):
    """Stagger the printed members of an explicit arpeggio; keep written releases."""
    adjusted = {}
    from music.strikes import PREFIX,offset
    for bar,items in enumerate(score.by_bar):
        if not any(n.elem.find('notations/arpeggiate') is not None or n.elem.get('id','').startswith(PREFIX) for n in items):
            continue
        chords = defaultdict(list)
        for n in items:
            chords[n.anchor].append(n)
        for chord in chords.values():
            if (contexts and len(chord)>1 and all(n.elem.get('id','').startswith(PREFIX)
                    and n.uid in tones and n.uid not in reserved and not n.tied_in and n.length
                    for n in chord)):
                ctx=contexts[bar]
                measured={}
                for n in chord:
                    tick=n.start+offset(n.elem)
                    at=ctx.seconds+ctx.elapsed(tick)
                    if tick<0 and bar:
                        prev=contexts[bar-1]
                        at=prev.seconds+prev.elapsed(score.spans[bar-1]+tick*prev.divisions/ctx.divisions)
                    if (not 0<=at<tones[n.uid][1]-.012 or abs(at-starts[n.uid])>.325
                            or not isfinite(at)):
                        break
                    measured[n.uid]=round(at,7)
                if len(measured)==len(chord):
                    for uid,at in measured.items():
                        tones[uid][0]=at
                        adjusted[uid]=tuple(tones[uid])
                    continue
            directions = {e.get('direction','up') for n in chord
                          for e in n.elem.findall('notations/arpeggiate')}
            if len(directions) != 1 or len(chord)<2:
                continue
            if any(n.uid not in tones or n.uid in reserved or n.tied_in
                   or not n.length or not n.visible or n.elem.find('notations/glissando') is not None
                   or tones[n.uid][0] != starts[n.uid] for n in chord):
                continue
            start = starts[chord[0].uid]
            length = min(tones[n.uid][1]-start for n in chord)
            spread = min(.15, .055*(len(chord)-1), .4*length)
            if spread < .014:
                continue
            order = sorted(chord, key=lambda n:n.midi, reverse='down' in directions)
            for i,n in enumerate(order[1:],1):
                tone = tones[n.uid]
                tone[0] = round(start + spread*i/(len(order)-1),7)
                adjusted[n.uid] = tuple(tone)
    return adjusted
