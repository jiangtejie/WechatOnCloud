from __future__ import annotations

import cv2
import numpy as np

from .ocr_types import DEFAULT_REGIONS, NormalizedRect


def crop(png: bytes, rect: NormalizedRect):
    arr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    if arr is None:
        raise ValueError('IMAGE_DECODE_FAILED')
    x, y, right, bottom = rect.to_pixels(arr.shape[1], arr.shape[0])
    return arr[y:bottom, x:right]


def region_changed(before_png: bytes, after_png: bytes, rect: NormalizedRect, threshold: float = 0.002) -> bool:
    try:
        a, b = crop(before_png, rect), crop(after_png, rect)
    except (ValueError, cv2.error):
        return False
    return a.shape == b.shape and float(np.mean(cv2.absdiff(a, b) > 8)) >= threshold


def foreground(area):
    background = np.median(area[::4, ::4], axis=(0, 1))
    return (np.max(np.abs(area - background), axis=2) > 18).astype(np.uint8)


def input_empty(png: bytes) -> bool:
    mask = foreground(crop(png, DEFAULT_REGIONS.input))
    # 仅容忍细窄闪烁光标。
    return not mask.any() or (cv2.boundingRect(mask)[2] <= 2 and mask.sum() <= 52)


def failure_marker(png: bytes) -> bool:
    area = crop(png, DEFAULT_REGIONS.messages)
    red = cv2.inRange(area, (0, 0, 185), (115, 115, 255))
    return any(7 <= w <= 36 and 7 <= h <= 36 and n >= 24
               for _, _, w, h, n in cv2.connectedComponentsWithStats(red)[2][1:])


def image_matches(png: bytes, raw: bytes, rect: NormalizedRect, *, anywhere=False) -> bool:
    """按前景框比对缩略图的形状和颜色；低信息量图片不自动确认。"""
    source = crop(raw, NormalizedRect(0, 0, 1, 1))
    if source.std(axis=(0, 1)).max() < 15:
        return False
    area = crop(png, rect)
    mask = foreground(area)
    boxes = cv2.connectedComponentsWithStats(cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8)))[2][1:]
    candidates = [(x, y, w, h) for x, y, w, h, _ in boxes if min(w, h) >= 24]
    candidates.sort(key=lambda b: b[1] + b[3], reverse=True)
    for x, y, w, h in candidates if anywhere else candidates[:1]:
        if abs(w * source.shape[0] / (h * source.shape[1]) - 1) > .06:
            continue
        if rect == DEFAULT_REGIONS.input and mask.sum() != mask[y:y+h, x:x+w].sum():
            return False
        expected = cv2.resize(source, (w, h), interpolation=cv2.INTER_AREA)
        diff = cv2.absdiff(area[y:y+h, x:x+w], expected)
        if diff.mean() < 10 and np.mean(diff > 35) < .04:
            return True
    return False
