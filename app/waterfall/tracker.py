"""Extract attacks from multiple scan lines. No dependence on nominal FPS or hand colours."""
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass

import cv2
import numpy as np

from vision.video import timed_frames


def _mask_score(band,top,y,t,regions,w,h):
    for item in regions:
        if not item['start_s']<=t<item['end_s']:
            continue
        x0,y0,x1,y1 = item['box']
        a,b = max(0,round(y0*h)-top),min(y-top,round(y1*h)-top)
        if a<b:
            band[a:b,round(x0*w):round(x1*w)] = 0


def _contrast(bgr,threshold):
    """Exactly max(B,G,R)>threshold without reducing a strided channel axis."""
    mask=cv2.inRange(bgr,(0,0,0),(threshold,)*3)
    return cv2.bitwise_not(mask,dst=mask)


def bar_evidence(frame,board,t,regions,background):
    """Cheap screen for vertical rectangles near the keybed. Colour is optional."""
    d,y = board.step,board.line
    top = max(0,y-round(8*d))
    bottom = y-max(1,round(.18*d))
    roi = frame[top:bottom]
    if len(roi)<8:
        return 0
    # Remove broad background without assuming a fixed hue or black background.
    kernel = np.ones((1,int(d*1.6)//2*2+1),np.uint8)
    light = cv2.morphologyEx(roi,cv2.MORPH_TOPHAT,kernel)
    dark = cv2.morphologyEx(roi,cv2.MORPH_BLACKHAT,kernel)
    mask = _contrast(cv2.max(light,dark),55)
    changed = _contrast(cv2.absdiff(roi,background[top:bottom]),36)
    _mask_score(mask,top,bottom,t,regions,board.width,board.height)
    mask = cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((max(3,round(d*.56)),3),np.uint8))
    _,_,stats,_ = cv2.connectedComponentsWithStats(mask)
    count = 0
    for x,r,w,h,area in stats[1:]:
        if (board.left<=x+w*.5<board.right and .24*d<=w<=1.35*d
                and h>=max(.81*d,w*1.04) and area>=w*h*.61
                and cv2.countNonZero(changed[r:r+h,x:x+w])/float(w*h)>.42):
            count+=1
    return count


@dataclass
class Pulse:
    start: float
    end: float
    first: int
    last: int
    color: tuple
    center: float
    clipped: bool = False


def _scan_distances(board,samples,start,end):
    """Avoid persistent banners and strike effects crossing the observation rows."""
    d = min(board.step,(board.line-3)/3.)
    base = np.unique(np.maximum(2,np.rint(d*np.array([.72,1.21,1.88,2.75]))).astype(int))
    pictures = [frame for t,frame in samples if t>=start and (end is None or t<end)]
    if len(pictures)<3:
        return base
    top = max(1,board.line-round(5.5*d))
    bottom = board.line-max(1,round(.35*d))
    # Subsample in x, never y. Only wide, stationary features are obstructions.
    left,right = int(board.left),int(board.right)
    stride = max(1,(right-left)//240)
    pieces = [pic[top:bottom,left:right:stride] for pic in pictures[::max(1,len(pictures)//5)]]
    background = np.median(pieces,axis=0).astype(np.int16)
    field = np.median(background,axis=0).astype(np.int16)
    obstruction = (np.abs(background-field).max(axis=2)>65).mean(axis=1)
    blocked = np.flatnonzero(obstruction>.16)+top
    if not blocked.size:
        return base
    distance = np.arange(max(2,round(.54*d)),board.line-top+1)
    distance = distance[np.min(abs(board.line-distance[:,None]-blocked),axis=1)>max(1,.08*d)]
    chosen = [int(k) for k in base if k in distance]
    for k in base:
        if k in chosen:
            continue
        allowed = [int(n) for n in distance if all(abs(n-p)>=max(2,.45*d) for p in chosen)]
        if not allowed:
            return base
        chosen.append(min(allowed,key=lambda n:abs(k-n)))
    return np.asarray(sorted(chosen))


def _background(samples,rows,start,end,step):
    available = [frame[rows] for t,frame in samples if t>=start and (end is None or t<end)]
    if not available:
        return None
    image = np.median(available,axis=0).astype(np.uint8)
    # Even an all-video ostinato can occupy its own column in most previews.
    # Prefer the surrounding dark or light field to a persistent bright bar.
    kernel = np.ones((1,round(1.5*step)//2*2+1),np.uint8)
    for row in image:
        op = cv2.MORPH_OPEN if np.median(row)<122 else cv2.MORPH_CLOSE
        smooth = cv2.morphologyEx(row[None],op,kernel)[0]
        select = cv2.absdiff(row,smooth).max(axis=1)>54
        row[select] = smooth[select]
    return image


def _spans(row,edges,step):
    for a,b in zip(edges[::2],edges[1::2]):
        if b-a<.22*step or b-a>6*step:
            continue
        if b-a>1.22*step:
            # A hard colour change can separate touching bars of a chord.
            cut = np.flatnonzero(np.abs(np.diff(row[a:b].astype(np.int16),axis=0)).max(1)>69)+a+1
            cut = [i for i in cut if min(i-a,b-i)>.22*step]
            if not cut:
                if abs((b-a)/step-round((b-a)/step))<.19:
                    cut = np.linspace(a,b,round((b-a)/step)+1)[1:-1].astype(int).tolist()
            for x,z in zip([a,*cut],[*cut,b]):
                if .23*step<=z-x<=1.53*step:
                    yield x,z
        else:
            yield a,b


class Lines:
    """Only short strips and completed key intervals survive the current frame."""
    def __init__(self,board,samples,start,end,regions):
        self.board = board
        self.regions = regions
        # Observe at four distinct distances above the glowing contact strip.
        self.dist = _scan_distances(board,samples,start,end)
        self.rows = board.line-self.dist
        self.background = _background(samples,self.rows,start,end,board.step)
        self.x,self.keys = zip(*board.lanes())
        self.radius = [board.step*(.26 if k%12 in (1,3,6,8,10) else .42) for k in self.keys]
        self.open = [{} for _ in self.rows]
        self.data = [defaultdict(list) for _ in self.rows]
        self.first = None
        self.last = None
        self.count = 0
        self.periods = []

    def _columns(self,row,edges):
        d = self.board.step
        for a,b in _spans(row,edges,d):
            # The two outer edges can round inward by one pixel in total.
            if b-a>=max(d,1.025*d-1):
                # Same-colour neighbouring black and white bars may overlap.
                # Both exposed outer edges must fit the *two* lane centres;
                # the midpoint of the union drifts towards the wider white key.
                k = bisect_left(self.x,a+.12*d)
                if (k+1<len(self.x) and self.radius[k]!=self.radius[k+1]
                        and abs(self.x[k]-self.radius[k]-a)<.12*d
                        and abs(self.x[k+1]+self.radius[k+1]-b)<.12*d):
                    yield k,self.x[k]
                    yield k+1,self.x[k+1]
                    continue
                if b-a>1.22*d:
                    continue
            x = (a+b)*.5
            k = bisect_left(self.x,x)
            if k==len(self.x) or k and x-self.x[k-1]<self.x[k]-x:
                k-=1
            if abs(self.x[k]-x)<=.24*d:
                yield k,x

    def scan(self,image,top,t,index):
        if self.first is None:
            self.first = t
        dt = (t-self.last) if self.last is not None else 0.
        if dt>0 and len(self.periods)<512:
            self.periods.append(dt)
        self.last = t
        self.count += 1
        edge = t-.5*dt
        raw = image[self.rows-top]
        if self.background is None:
            self.background = np.zeros_like(raw)
        diff = cv2.absdiff(raw,self.background)
        # Max channel contrast also admits pale grey note bars. Do not use
        # brightness changes within the keyboard as a second independent vote.
        mask = _contrast(diff,50)
        for region in self.regions:
            if region['start_s']<=t<region['end_s']:
                a,b,c,e = region['box']
                keep = (self.rows>=b*self.board.height)&(self.rows<e*self.board.height)
                mask[keep,round(a*self.board.width):round(c*self.board.width)] = 0
        # Padding keeps bars touching either frame edge. Find transitions for
        # all strips together instead of building four int64 difference arrays.
        padded=cv2.copyMakeBorder(mask,0,0,1,1,cv2.BORDER_CONSTANT,value=0)
        transitions=padded[:,:-1]!=padded[:,1:]
        for j,(row,active) in enumerate(zip(raw,self.open)):
            seen = set()
            for k,x in self._columns(row,np.flatnonzero(transitions[j]).tolist()):
                key = self.keys[k]
                if key in seen:
                    continue
                seen.add(key)
                if key not in active:
                    color = tuple(map(int,row[int(x)]))
                    active[key] = Pulse(edge,t,index,index,color,x,dt==0.)
                else:
                    active[key].last = index
                    active[key].end = t
            for key in active.keys()-seen:
                pulse = active.pop(key)
                pulse.end = edge
                self.data[j][key].append(pulse)

    def finish(self):
        for j,active in enumerate(self.open):
            for key,pulse in active.items():
                pulse.end = self.last
                self.data[j][key].append(pulse)
        return _decode(self)



def _speed(lines,period):
    """Estimate seconds per white key from travel delays, with a reverse control."""
    keydist = lines.dist/lines.board.step
    observations = []
    for j in range(2,len(lines.data)):
        for i in range(j-1):
            span = keydist[j]-keydist[i]
            for p,far in lines.data[j].items():
                near = [x for x in lines.data[i].get(p,()) if x.end-x.start>=period*.86]
                starts = [x.start for x in near]
                for f in far:
                    if f.end-f.start<period*.86:
                        continue
                    k = bisect_left(starts,f.start-.44*span)
                    for n in near[k:k+8]:
                        if n.start>f.start+.44*span:
                            break
                        for at,delay in ((n.start,n.start-f.start),(n.end,n.end-f.end)):
                            if period*.6<=abs(delay)<=.44*span:
                                observations.append((at+keydist[i]*delay/span,delay/span))
    if not observations:
        return None,0,0,{}
    stamps,values = np.asarray(sorted(observations)).T
    # Round to motion bins, never to the audio meter or output MIDI timebase.
    radius = max(.009,period*.68)
    bins = np.arange(.004,.44,radius*.45)
    def mode(region):
        ordered = np.sort(region)
        def votes(xs):
            return np.searchsorted(ordered,xs+radius)-np.searchsorted(ordered,xs-radius)
        forward,reverse = votes(bins),votes(-bins)
        k = int(forward.argmax())
        if not forward[k]:
            return 0.,0,int(reverse.max())
        speed = float(np.median(region[abs(region-bins[k])<=radius]))
        return speed,int(forward[k]),int(reverse.max())
    speed,down,up = mode(values)
    local = {}
    # Use separate estimates around changing scroll speeds. Rendering speed is
    # not a tempo or a duration in beats. Do not retime the performance.
    for k in range(int(lines.first*2),round(lines.last*2)+1):
        a,b = np.searchsorted(stamps,[k*.5-1.6,k*.5+1.6])
        if b-a<10:
            continue
        estimate,forward,reverse = mode(values[a:b])
        if (forward>=max(9,reverse*1.6) and abs(estimate-speed)>max(.018,.19*speed)):
            local[k]=estimate
    return speed,down,up,local


def _decode(lines):
    period = float(np.median(lines.periods)) if lines.periods else .04
    velocity,down,up,local = _speed(lines,period)
    info = dict(frames=lines.count,frame_period_s=round(period,6),down=down,up=up)
    info['scan_rows'] = lines.rows.tolist()
    if not velocity or down<4 or down<=up*1.25:
        return [],info
    info['seconds_per_key'] = round(velocity,5)
    info['local_speed_windows'] = len(local)
    distances = lines.dist/lines.board.step
    by_key = defaultdict(list)
    for j,row in enumerate(lines.data):
        for key,pulses in row.items():
            for pulse in pulses:
                if pulse.end-pulse.start>=period*.7:
                    peak = pulse.start+distances[j]*velocity
                    speed = local.get(round(peak*2),velocity)
                    by_key[key].append((pulse.start+distances[j]*speed,j,pulse))
    events = []
    for key,edges in by_key.items():
        edges.sort(key=lambda item:item[0])
        used = set()
        for k,(t,j,_) in enumerate(edges):
            if k in used:
                continue
            expected = local.get(round(t*2),velocity)
            tol = max(.015,1.28*period,.19*expected)
            selected = {j:k}
            for l in range(k+1,len(edges)):
                v,i,pulse = edges[l]
                if v-t>2*tol:
                    break
                if i not in selected and l not in used:
                    selected[i] = l
            if len(selected)<2:
                continue
            group = [(distances[i],edges[l][2]) for i,l in selected.items()]
            group.sort(key=lambda r:r[0])
            (near,a),(far,b) = group[0],group[-1]
            delay = a.start-b.start
            if delay<period*.55 and not b.clipped:
                continue
            measured = delay/(far-near)
            if not b.clipped and abs(measured-expected)>max(.48*expected,1.18*period/(far-near)):
                continue
            speed = expected
            if len(group)>=3 and not b.clipped:
                # The difference of two frame-centred measurements carries
                # nearly a frame of uncertainty. Avoid amplifying this into a
                # large timing lead when extrapolating on a low-resolution grid.
                noise = .65*period/(far-near)
                residual = measured-expected
                change = min(.30*expected,max(0.,abs(residual)-noise))
                speed += change if residual>0 else -change
            # A clipped first edge can still have a clean release. Exclude
            # truncated scan lines from the attack fit whenever possible.
            starts = [p.start+d*speed for d,p in group if not p.clipped]
            onset = float(np.median(starts)) if starts else lines.first
            ends = [min(p.end+d*local.get(round((p.end+d*speed)*2),speed),lines.last) for d,p in group]
            release = float(np.median(ends))
            if release-onset<max(.014,.62*period):
                continue
            agree = sum(abs(z-release)<=tol*1.7 for z in ends)
            if len(group)==2 and (agree<2 or far-near<.57):
                continue
            used.update(selected.values())
            by_score = len(group)>=3 and agree>=len(group)-1
            events.append(dict(lane=int(key),onset_s=round(onset,6),offset_s=round(release,6),
                               first_frame=b.first,last_frame=a.last,x=round(a.center,2),
                               rgb=a.color[::-1],lines=len(group),visible=True,
                               reliable=bool(by_score and starts),edge_clipped=not bool(starts)))
    events.sort(key=lambda r:(r['onset_s'],r['lane']))
    # An in-bar glyph or a rounded corner can split off a one-frame shard.
    # Require all three clues: displaced towards a neighbour, same colour,
    # and that neighbour has an independently sustained leading edge.
    centres = dict(zip(lines.keys,lines.x))
    times = [e['onset_s'] for e in events]
    def fragment(r,previous):
        # A merged black/white edge may separate for only one frame when
        # one key is released. Verify both neighbouring bars independently.
        tail=(previous is not None and previous['lines']==4 and previous['reliable']
              and previous['offset_s']-previous['onset_s']>=4*period
              and abs(r['onset_s']-previous['offset_s'])<=.6*period
              and r['lines']==2 and r['offset_s']-r['onset_s']<=1.6*period)
        if r['lines']>=4 or not tail and r['offset_s']-r['onset_s']>1.25*period:
            return False
        dx = r['x']-centres[r['lane']]
        if not tail and abs(dx)<.09*lines.board.step:
            return False
        a = bisect_left(times,r['onset_s']-min(.14,3*period))
        b = bisect_left(times,r['onset_s']+1.2*period)
        for other in events[a:b]:
            side = other['lane']-r['lane']
            duration=other['offset_s']-other['onset_s']
            # A letter can break the trailing edge of a long bar. Only let
            # that bar veto a one-frame shard when all four leading edges
            # were observed and the shard sits inside the neighbouring bar.
            contained=(r['lines']==2 and abs(dx)>=.15*lines.board.step
                       and other['lines']==4 and not other['edge_clipped']
                       and duration>=5*period and other['onset_s']<=r['onset_s']
                       and other['offset_s']>=r['offset_s'])
            if abs(side)!=1 or duration<3*period:continue
            trailing=(tail and other['lines']==4 and other['reliable']
                      and 0<=r['onset_s']-other['onset_s']<=1.25*period
                      and other['offset_s']>=r['offset_s']+period)
            if not trailing and (dx*side<.09*lines.board.step or not (other['reliable'] or contained)
                                 or r['offset_s']-r['onset_s']>1.25*period):
                continue
            one,two = np.array(r['rgb'],float),np.array(other['rgb'],float)
            limit=.18 if trailing or not other['reliable'] else .30
            if np.abs(one/max(1.,one.sum())-two/max(1.,two.sum())).sum()<limit:
                return True
        return False
    last,result = {},[]
    for r in events:
        early = last.get(r['lane'])
        if fragment(r,early):
            continue
        if early:
            if r['onset_s']-early['onset_s']<max(.027,period*.9):
                continue
            # Overlapping estimates are two attacks only when the upper
            # lines prove a separate leading edge. Keep a non-negative gap.
            early['offset_s'] = min(early['offset_s'],r['onset_s'])
        result.append(r)
        last[r['lane']] = r
    info['attacks'] = len(result)
    return result,info


def _candidates(board,audio):
    yield board
    if board.manual or board.origin is not None or not audio:
        return
    # A flat graphic laid over a real piano can follow the outer white edges
    # while individual black keys have perspective and lens distortion. Test
    # that independent drawing grid, without committing to its absolute octave.
    if 49.8<=(board.right-board.left)/board.step<=54.2:
        from .geometry import manual_board
        for mirror in (False,True):
            option=manual_board((board.width,board.height),dict(low=21,high=108,mirror=mirror,
                left=board.left/board.width,right=board.right/board.width,line=board.line/board.height))
            option.origin=None
            option.manual=False
            yield option


def _select(options,audio,hint):
    rows,stats = options[0].finish()
    if len(options)==1:
        return rows,stats
    from .alignment import assign
    best = assign(options[0].board,rows,audio,hint)[1].get('matched',0)
    for track in options[1:]:
        trial,info = track.finish()
        n = assign(track.board,trial,audio,hint)[1].get('matched',0)
        # Favor the direct geometric fit unless the independent audio clearly
        # resolves the ambiguity. Unconfirmed alternatives never produce MIDI.
        if n>=max(8,best*1.12):
            rows,stats,best = trial,dict(info,overlay_step=track.board.step),n
    return rows,stats


def extract(src,scene,emit,*,audio=None,hint=None):
    """One sequential, bounded decoder pass for all calibrated shots."""
    groups = [[Lines(option,scene.samples,t,z,scene.info['regions'])
               for option in _candidates(board,audio)] for t,z,board in scene.boards]
    tracks = [track for group in groups for track in group]
    top = min(int(min(track.rows)) for track in tracks)
    bottom = max(int(max(track.rows))+1 for track in tracks)
    total = scene.info.get('duration_s') or 0
    j,next_update = 0,10
    with timed_frames(src,scene.info['size'],band=(top,bottom)) as frames:
        for index,(t,frame) in enumerate(frames):
            while j+1<len(groups) and t>=scene.boards[j+1][0]:
                j+=1
            for track in groups[j]:
                track.scan(frame,top,t,index)
            if t>=next_update:
                emit(f'读取瀑布流 {t:.1f} / {total:.1f} 秒' if total else f'读取瀑布流 {t:.1f} 秒')
                next_update = t+10
    return [_select(group,audio,hint) for group in groups]
