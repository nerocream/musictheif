"""Small local glyph templates shared by metronome and printed-digit readers."""
from functools import lru_cache
from pathlib import Path
import os

import cv2
import numpy as np


def _normal(image):
    glyph=cv2.resize(image,(18,26),interpolation=cv2.INTER_LINEAR).astype(np.float32).ravel()
    return glyph/max(float(np.linalg.norm(glyph)),1.)


@lru_cache(maxsize=2)
def _alphabet(bold=False):
    try:from PIL import ImageFont
    except ImportError:return np.empty(0,dtype=np.float32)
    fonts=Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'
    choices=[]
    names=(('timesbd.ttf','georgiab.ttf','cambriab.ttf','arialbd.ttf','calibrib.ttf')
           if bold else ('times.ttf','georgia.ttf','cambria.ttc','arial.ttf','calibri.ttf'))
    for name in names:
        for height in (14,21,32):
            try:font=ImageFont.truetype(str(fonts/name),height)
            except OSError:continue
            glyphs=[]
            for n in '0123456789':
                mask=font.getmask(n,mode='L')
                img=np.asarray(mask,dtype=np.uint8).reshape(mask.size[::-1])
                x,y,w,h=cv2.boundingRect((img>=88).astype(np.uint8))
                if not w or not h:break
                glyphs.append(_normal(img[y:y+h,x:x+w]))
            if len(glyphs)==10:choices.append(glyphs)
    return np.asarray(choices,dtype=np.float32)
