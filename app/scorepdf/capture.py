"""Render a page at a time. Keep printed order, including verbatim repeats."""
from math import isfinite
from pathlib import Path

import cv2
import numpy as np
import pypdfium2 as pdf

from scorevideo.capture import barlines
from scorevideo.detect import systems, columns, bounds


def _render(page):
    width, height = page.get_size()
    if not all(isfinite(x) and x > 0 for x in (width, height)):
        raise ValueError('页面尺寸无效')
    # Retain about 13 pixels per staff space on an A4 / Letter page. A
    # two-page spread needs twice the horizontal resolution, not twice the RAM
    # per dimension. Never trust the PDF's unscaled media box as a pixel size.
    target = 3200 if width > 1.12 * height else 1600
    scale = min(target / width, 3400 / height)
    if min(width, height) * scale < 48:
        raise ValueError('页面过窄')
    bitmap = page.render(scale=scale, grayscale=True, may_draw_forms=False)
    try:
        return bitmap.to_numpy().reshape(bitmap.height, bitmap.width).copy()
    finally:
        bitmap.close()


def _boundaries(image, top, bottom, space, left, right):
    # Crossing stems are almost continuous, but lack the stroke running
    # through both staves. Group double/final barlines into a single boundary.
    band = image[top:bottom+1]
    xs = []
    for x in barlines(image, top, bottom, space):
        if x < left - space or x > right + space:
            continue
        if (band[:, max(0, x-1):x+2] < 193).mean(axis=0).max() < .965:
            continue
        if xs and x - xs[-1] < 1.15 * space:
            xs[-1] = (xs[-1] + x) // 2
        else:
            xs.append(x)
    if not xs or xs[0] - left > 1.6 * space:
        xs.insert(0, left)
    if right - xs[-1] > 4 * space:
        xs.append(right)
    return xs


def _locate(image):
    found = systems(image)
    rotation = 0
    # Some scanners store the music sideways without a PDF rotation flag.
    # Do not reinterpret an empty or text-only page as a run of blank bars.
    if not found:
        sideways = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
        # A portrait page seen sideways was initially rendered at spread
        # resolution. Return to the same scale as an upright PDF.
        h,w = sideways.shape
        if w > 1600 and h>w:
            sideways = cv2.resize(sideways,(1600,round(h*1600/w)),interpolation=cv2.INTER_AREA)
        found = systems(sideways)
        if not found:
            return image, [], 0
        image,rotation = sideways,90
    # On printed pages the clef and key leave more ink at the beginning.
    # Only rotate when a clear left margin can be distinguished.
    votes = []
    for r in found:
        pad = round(5 * r.space)
        strip = image[r.top:r.bottom, r.left:r.right]
        votes.append(float(strip[:, -pad:].mean() - strip[:, :pad].mean()) * (-1 if r.dark else 1))
    trend = float(np.median(votes))
    if rotation and abs(trend) < 4:
        return image, [], 0
    if (rotation and trend<0) or (len(votes)>=2 and trend<-6 and sum(v<0 for v in votes)>=.75*len(votes)):
        flipped = cv2.rotate(image, cv2.ROTATE_180)
        upright = systems(flipped)
        if len(upright)>=len(found) or rotation:
            return flipped, columns(upright), rotation+180
    return image, columns(found), rotation


def _strips(image, work, number, first):
    image, pages, rotation = _locate(image)
    h, w = image.shape
    result = []
    for page in pages:
        for r in page:
            x, y, xx, yy = bounds(r, page, w, h)
            # The centre between two dense systems can cut low ledger
            # notes and their accents. Keep a little extra evidence outside
            # the model's four-space crop, never the neighbouring staff.
            if len(page) > 1:
                index = page.index(r)
                clearance = round(r.space*3.6)
                if index:
                    y = min(y, max(0, r.top-round(6.4*r.space), page[index-1].bottom+clearance))
                if index+1 < len(page):
                    yy = max(yy, min(h, r.bottom+round(6.4*r.space), page[index+1].top-clearance))
            crop = image[y:yy, x:xx]
            if r.dark:
                crop = 255 - crop
            top, bottom = r.top - y, r.bottom - y
            left, right = r.left - x, r.right - x
            space = round(r.space, 4)
            edges = _boundaries(crop, top, bottom, space, left, right)
            name = f'line-{first+len(result):05}.png'
            ok, encoded = cv2.imencode('.png', crop, [cv2.IMWRITE_PNG_COMPRESSION, 2])
            if not ok:
                raise ValueError('无法保存谱行')
            (work/name).write_bytes(encoded.tobytes())
            # There is deliberately no invented video timeline.
            row = dict(file=name, page=number, line=len(result)+1, staves=r.staves,
                       space=space, top=top, bottom=bottom, left=left, right=right,
                       bars=edges, start_s=None, end_s=None, cursors=[])
            if rotation:
                row['rotation'] = rotation
            result.append(row)
    return result


def capture(source, work, emit):
    cv2.setNumThreads(1)
    rows = []
    skipped = []
    try:
        doc = pdf.PdfDocument(Path(source))
    except pdf.PdfiumError as exc:
        if exc.err_code == pdf.raw.FPDF_ERR_PASSWORD:
            raise ValueError('PDF 需要密码。请先用阅读器打开并另存可读取的副本。') from exc
        raise ValueError('无法打开这份 PDF，请确认文件完整且能在阅读器中打开。') from exc
    with doc:
        count = len(doc)
        if not count:
            raise ValueError('PDF 中没有可读取的页面。')
        for i in range(count):
            emit(f'PDF · 第 {i+1} / {count} 页')
            try:
                page = doc[i]
                try:
                    image = _render(page)
                finally:
                    page.close()
                group = _strips(image, work, i+1, len(rows))
                del image
            except (pdf.PdfiumError, ValueError, cv2.error, OverflowError):
                skipped.append(dict(page=i+1, reason='页面无法读取'))
                continue
            if not group:
                skipped.append(dict(page=i+1, reason='未检测到清晰五线谱'))
            rows.extend(group)
    if not rows:
        raise ValueError('PDF 中未找到清晰的钢琴五线谱。请检查页面方向，或换用清晰、平整的原谱。')
    return rows, dict(pages=count, strips=len(rows), skipped_pages=skipped, unstable=0)
