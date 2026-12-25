"""The test lab creates x264/overlay clips. The desktop build only reads them."""
from functools import lru_cache
import hashlib
import json
from pathlib import Path


@lru_cache(maxsize=1)
def fixture_encoder():
    root=Path(__file__).resolve().parents[2]
    spec=json.loads((root/'config/components.json').read_text(encoding='utf8'))['ffmpeg']
    path=root/'tools/ffmpeg.exe'
    with path.open('rb') as src:
        if hashlib.file_digest(src,'sha256').hexdigest()!=spec['sha256']:
            raise ValueError('Unrecognized fixture encoder')
    return path
