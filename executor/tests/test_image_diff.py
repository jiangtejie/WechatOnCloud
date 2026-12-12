from __future__ import annotations

import cv2
import numpy as np

from app.image_diff import region_changed
from app.ocr_types import NormalizedRect


def png(arr):
    _, buf = cv2.imencode('.png', arr)
    return buf.tobytes()


def test_region_changed_detects_bubble():
    before = np.zeros((600, 600, 3), np.uint8)
    after = before.copy()
    after[100:130, 100:130] = 255
    assert region_changed(png(before), png(after), NormalizedRect(0, 0, 1, 1)) is True
    assert region_changed(png(before), png(before.copy()), NormalizedRect(0, 0, 1, 1)) is False
