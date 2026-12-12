from __future__ import annotations

from .ocr_types import NormalizedRect


def region_changed(before_png: bytes, after_png: bytes, rect: NormalizedRect, threshold: float = 0.002) -> bool:
    """比较消息区裁剪的平均灰度差；图片气泡没有文本，只能靠画面变化复核。"""
    import cv2
    import numpy as np

    before = cv2.imdecode(np.frombuffer(before_png, np.uint8), cv2.IMREAD_COLOR)
    after = cv2.imdecode(np.frombuffer(after_png, np.uint8), cv2.IMREAD_COLOR)
    if before is None or after is None:
        return False
    height = min(before.shape[0], after.shape[0])
    width = min(before.shape[1], after.shape[1])
    if height <= 0 or width <= 0:
        return False
    x1, y1, x2, y2 = rect.to_pixels(width, height)
    a = cv2.cvtColor(before[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY).astype(np.float32)
    b = cv2.cvtColor(after[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY).astype(np.float32)
    if a.shape != b.shape:
        return True
    diff = np.abs(a - b)
    return float(np.mean(diff > 8)) >= threshold
