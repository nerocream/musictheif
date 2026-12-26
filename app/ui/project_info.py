"""Read-only compatibility for project summaries. Never rewrite a draft on load."""
from math import isfinite

from .common import load_json


def record(value):
    return value if isinstance(value,dict) else {}


def _number(value,default=0):
    if isinstance(value,bool):return default
    try:
        number=float(value)
    except (ValueError,TypeError,OverflowError):
        return default
    return number if isfinite(number) and number>=0 else default


def _strings(data,*fields):
    for key in fields:
        if key in data and (not isinstance(data[key],str) or '\0' in data[key]):
            data.pop(key)


def project_details(folder):
    """Accept flag-only reports, missing fields and numeric strings from older runs."""
    meta=record(load_json(folder/'run.json'))
    _strings(meta,'title','mode','source','started')
    if not meta.get('title'):meta['title']=folder.parent.name or folder.name
    for key in ('origin','vision','scene','performance','waterfall','scorevideo',
                'feedback','music','comparison','cloud'):
        if key in meta:
            if not isinstance(meta[key],dict):
                del meta[key]
                continue
            _strings(meta[key],'reason','video','status')
    _strings(meta.get('origin',{}),'url','site')
    if 'audio_seconds' in meta:meta['audio_seconds']=_number(meta['audio_seconds'])
    scene=meta.get('scene',{})
    if 'duration_s' in scene:scene['duration_s']=_number(scene['duration_s'])
    v=meta.get('vision',{})
    keys=v.get('white_range')
    if not (isinstance(keys,list) and len(keys)==2 and all(type(k) is int and 0<=k<=127 for k in keys)):
        v.pop('white_range',None)
    for data,fields in ((v,('frames','usable_frames','candidates')),
                        (meta.get('performance',{}),('note_ons',)),
                        (meta.get('scorevideo',{}),('issues','skipped'))):
        for key in fields:
            if key in data:
                count=_number(data[key],None)
                if count is None:data.pop(key)
                else:data[key]=int(count)
    for field in ('alignment','mediapipe','cloud'):
        if field in v and not isinstance(v[field],dict):v.pop(field)
    return meta


def editable_layout(score):
    # Keep uncertain layouts viewable without treating them as piano scores.
    return _number(score.get('project_staves',2)) in (1,2)


def draft_summary(folder,estimate=0):
    """Only count labels here. The editor validates the complete saved state."""
    video=(folder/'vision/fingering.json').is_file()
    path=folder/('vision' if video else 'editing')/'decisions.json'
    decisions=record(load_json(path))
    edited=any(decisions.get(k) for k in ('measures','manual','labels'))
    labels=record(decisions.get('labels'))
    if video and (labels or estimate is None):
        notes=record(load_json(folder/'vision/fingering.json')).get('notes')
        if isinstance(notes,list):
            estimate=sum(bool(r.get('finger')) and str(r.get('input_id')) not in labels
                         for r in notes if isinstance(r,dict))
    return video,edited,estimate or 0
