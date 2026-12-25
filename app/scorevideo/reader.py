"""Local TrOMR adapter, invoked only for stable digital staves in a private process."""
from contextlib import contextmanager
from copy import copy,deepcopy
from collections import Counter,deque
from concurrent.futures import ThreadPoolExecutor
from threading import local
from hashlib import sha256
from pathlib import Path
import json
import sys
import xml.etree.ElementTree as ET


def _load():
    from compute import cores,threads
    from engine import bundle
    sys.path.insert(0, str(bundle('homr')))
    import cv2
    import onnxruntime as ort
    cv2.setNumThreads(1)
    # This process is exclusively for homr. Limit all three sessions without
    # modifying the library or the application's audio/hand recognition runtime.
    class Session(ort.InferenceSession):
        def __init__(self, *args, **kwargs):
            opt=ort.SessionOptions()
            opt.intra_op_num_threads=4 if cores()>=16 else threads('cpu')
            opt.inter_op_num_threads=1
            opt.add_session_config_entry('session.intra_op.allow_spinning','0')
            kwargs.setdefault('sess_options',opt)
            kwargs['providers']=['CPUExecutionProvider']
            super().__init__(*args,**kwargs)
    ort.InferenceSession=Session
    from homr import staff_parsing as parser
    config=parser.Config()
    config.use_gpu_inference=config.use_coreml_encoder=False
    return parser,config


def _read(pic, row, parser, config, margin=4.):
    from homr.model import Staff, StaffPoint
    s=row['space']
    x=max(0,round(row['left']-2*s))
    y=max(0,round(row['top']-margin*s))
    strip=pic[y:round(row['bottom']+margin*s),x:round(row['right']+2*s)]
    size=parser.get_tr_omr_canvas_size(strip.shape)
    canvas=parser.center_image_on_canvas(strip,size)
    dy=(canvas.shape[0]-size[1])//2
    sx,sy=size[0]/strip.shape[1],size[1]/strip.shape[0]
    lines=[dy+(row['top']-y+i*s)*sy for i in range(5)]
    if row['staves']==2:
        lines.extend(dy+(row['bottom']-y+(i-4)*s)*sy for i in range(5))
    staff=Staff([StaffPoint(float((k-x)*sx),lines,0) for k in (row['left'],row['right'])])
    staff.is_grandstaff=row['staves']==2
    tokens=parser.parse_staff_tromr(staff,canvas,config)
    result=parser.read_numbers(canvas,tokens,staff)
    for sym in result:
        point=parser._get_symbol_center(sym)
        if point:
            sym.image_coordinates=(float(x+point[0]/sx),float(y+(point[1]-dy)/sy))
    return result


def _quality(tokens, row):
    from homr.transformer.vocabulary import is_lower_position
    notes=[v for v in tokens if v.rhythm.startswith('note')]
    marks=sum('barline' in v.rhythm or v.rhythm.startswith('repeat') for v in tokens)
    # homr 1.0.0 stops decoding at 608 tokens. A saturated sequence may
    # omit the rest of a bar, but long, complete rows are valid.
    if not notes or len(tokens)>=607:
        return -10
    score=4
    if row['staves']==2:
        score-=2*int(not any(is_lower_position(v.position) for v in tokens))
        if len(row['bars'])>=4 and marks<len(row['bars'])-2:
            score-=2
    return score


def _proof(tokens,parser,meter):
    """Check durations after homr has resolved voices, chords and tuplets."""
    from homr.music_xml_generator import generate_xml,XmlGeneratorArguments,last_time_signatures
    from homr.transformer.vocabulary import EncodedSymbol
    from scoreedit import Notation
    symbols=parser._clean_up_voice(deepcopy(tokens)+[EncodedSymbol('newline')])
    root=generate_xml(XmlGeneratorArguments(),[symbols],'',inherited_times=[meter])
    score=Notation(root)
    pitches=Counter()
    irregular=0
    for index,(ctx,group,span) in enumerate(zip(score.contexts,score.by_bar,score.spans)):
        num=ctx.attributes.findtext('time/beats','')
        den=ctx.attributes.findtext('time/beat-type','')
        if num.isdigit() and den.isdigit() and int(den):
            length=int(num)*4*ctx.divisions/int(den)
            # A short bar may be a pickup. Never invent notes or rests for it.
            if span>length+.001:irregular+=1
        pitches.update((index,n.staff,n.midi) for n in group if not n.rest)
    return irregular,pitches,len(score.bars),last_time_signatures(root)[0]


def _verify_meter(tokens,image,row,parser,config,meter):
    """Prefer a clean re-read only if every bar keeps exactly the same pitches."""
    try:
        bad,keys,count,signature=_proof(tokens,parser,meter)
        if not bad or row.get('alternate') or not keys:return tokens,signature
        row['rechecked']=True
        retry=_read(image,row,parser,config,3.)
        if _quality(retry,row)<3:return tokens,signature
        other,notes,bars,after=_proof(retry,parser,meter)
        if (other<bad and keys==notes and count==bars and signature==after
                and [s.rhythm for s in tokens if s.rhythm.startswith('timeSignature')]==
                    [s.rhythm for s in retry if s.rhythm.startswith('timeSignature')]):
            row['alternate']=True
            return retry,signature
        return tokens,signature
    except (ValueError,TypeError,IndexError,ArithmeticError,KeyError,RuntimeError):
        # Optional checks must not erase a readable first pass.
        return tokens,meter


class _StaffInference:
    """Share immutable ONNX weights, never a session's mutable I/O binding."""
    def __init__(self,model):
        self.model=model
        self.state=local()

    def predict(self,image):
        if not hasattr(self.state,'worker'):
            worker=copy(self.model)
            worker.encoder=copy(self.model.encoder)
            worker.decoder=copy(self.model.decoder)
            worker.encoder.io_binding=worker.encoder.encoder.io_binding()
            worker.decoder.io_binding=worker.decoder.net.io_binding()
            self.state.worker=worker
        return self.state.worker.predict(image)


@contextmanager
def _workers(rows,config):
    from compute import cores,memory_tight
    if cores()<8 or sum(not row.get('cut') for row in rows)<3 or memory_tight(2048):
        yield None
        return
    # Only this private reader process uses homr. Initialise its lazy
    # singletons once, before the first independent staves enter inference.
    try:
        from homr import staff_parsing_tromr as tromr,number_recognition
        previous=tromr.inference
        model=previous if previous is not None else tromr.Staff2Score(config)
        number_recognition._get_reader()
        shared=_StaffInference(model)
        pool=ThreadPoolExecutor(2,thread_name_prefix='staff')
    except (ImportError,AttributeError,RuntimeError,TypeError,OSError,MemoryError):
        # The bundled serial reader can also work without the optional
        # number reader, or on machines unable to allocate a second worker.
        yield None
        return
    try:
        tromr.inference=shared
        with pool:
            yield pool
    finally:
        tromr.inference=previous


def _first_read(data,row,parser,config):
    import cv2
    import numpy as np
    image=cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_GRAYSCALE)
    if image is None or row['space']<2.85:
        return None,None
    return image,_read(image,row,parser,config)


def _ordered(rows,pool,parser,config,cache):
    """Bound decoded images to a few rows. Meter and retries stay ordered."""
    pending=deque()
    source=iter(rows)
    more=True
    while more or pending:
        while more and len(pending)<(3 if pool else 1):
            row=next(source,None)
            if row is None:
                more=False
                break
            key=data=future=None
            if not row.get('cut'):
                data=Path(row['file']).read_bytes()
                key=(sha256(data).digest(),row['staves'],row['top'],row['bottom'],
                     row['left'],row['right'],row['space'])
                if (pool and not any(item[1]==key for item in pending)
                        and not any(k[0]==key for k in cache)):
                    try:
                        future=pool.submit(_first_read,data,row,parser,config)
                    except (RuntimeError,OSError,MemoryError):
                        # Complete queued rows in order and read the rest
                        # directly if no more worker threads can be created.
                        pool=None
            pending.append((row,key,data,future))
        if pending:
            yield pending.popleft()


def recognize(rows,report):
    parser,config=_load()
    with _workers(rows,config) as pool:
        _assemble(rows,report,parser,config,pool)


def _assemble(rows,report,parser,config,pool):
    import cv2
    from homr.music_xml_generator import generate_xml,XmlGeneratorArguments
    from homr.transformer.vocabulary import EncodedSymbol
    symbols=[]
    cache={}
    meter=None
    for index,(row,geometry,data,future) in enumerate(_ordered(rows,pool,parser,config,cache)):
        print(f'谱行 {index+1} / {len(rows)}',flush=True)
        if row.get('cut'):
            row['skip']=row['cut']
            continue
        key=geometry,meter
        try:
            if key in cache:
                tokens,meter=deepcopy(cache[key])
                row['cached']=True
            else:
                image,tokens=(future.result() if future is not None
                              else _first_read(data,row,parser,config))
                if image is None:
                    row['skip']='谱线间距过小'
                    continue
                quality=_quality(tokens,row)
                if quality<3:
                    # Retry only a weak row. Keep the measured boundaries.
                    adjusted=cv2.createCLAHE(clipLimit=1.8,tileGridSize=(12,4)).apply(image)
                    retry=_read(adjusted,row,parser,config,4.8)
                    if _quality(retry,row)>quality:
                        tokens=retry
                        row['alternate']=True
                if _quality(tokens,row)>=3:
                    tokens,meter=_verify_meter(tokens,image,row,parser,config,meter)
                if len(cache)>=32:cache.pop(next(iter(cache)))
                cache[key]=deepcopy(tokens),meter
            quality=_quality(tokens,row)
            if quality<0:
                row['skip']='未读到稳定的音符序列'
                continue
            if quality<3:row['weak']=True
            row['explicit_meter']=any(t.rhythm.startswith('timeSignature') for t in tokens)
            # Encode the source row in the temporary coordinate annotation.
            # The parent consumes and strips these before publishing the XML.
            for item in tokens:
                if item.image_coordinates is not None:
                    x,y=item.image_coordinates
                    item.image_coordinates=(max(0,x),index*10000+max(0,y))
            symbols.extend(tokens)
            symbols.append(EncodedSymbol('newline'))
        except (ValueError,TypeError,IndexError,ArithmeticError,RuntimeError,cv2.error) as exc:
            row['skip']='本行未能解析'
            report.append(f'{index+1} {type(exc).__name__}')
    if not symbols:return
    root=generate_xml(XmlGeneratorArguments(),[parser._clean_up_voice(symbols)],'')
    ET.ElementTree(root).write('raw.musicxml',encoding='utf-8',xml_declaration=True)


if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    import engine  # apply offline defaults before library imports
    items=json.loads(Path('strips.json').read_text('utf8'))
    warnings=[]
    recognize(items,warnings)
    Path('read.json').write_text(json.dumps(dict(rows=items,warnings=warnings),ensure_ascii=False),'utf8')
