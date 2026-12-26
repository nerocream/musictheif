"""Build desktop task options independently of Qt and heavy model imports."""
import json
import os


def desktop_options(prefs,overrides):
    # A vision retry reuses a score and accepts fewer options than a new job.
    options=dict(device=prefs.get('device','auto'),compare=prefs.get('compare',True))
    if overrides.get('action')!='retry':
        options.update(vision=prefs.get('vision',True),waterfall=prefs.get('waterfall',True),
                       sheet=prefs.get('sheet',True),cloud_music=prefs.get('cloud_music',False),
                       feedback=prefs.get('feedback',True),reuse=prefs.get('reuse',True))
    options.update(overrides)
    return options


def request_bytes(args):
    # Encode before launching. An invalid setting must not leave a worker
    # waiting on stdin and the entire queue waiting on that worker.
    text=json.dumps(args,ensure_ascii=False,allow_nan=False,default=os.fspath)
    return (text+'\n').encode('utf8')
