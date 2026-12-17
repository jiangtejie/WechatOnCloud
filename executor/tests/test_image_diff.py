from __future__ import annotations

import cv2
import numpy as np

from app.image_diff import region_changed
from app.ocr_types import NormalizedRect


def png(arr):
    _, buf = cv2.imencode('.png', arr)
    return buf.tobytes()


def test_enhanced_crop_excludes_clock_and_maps_coordinates():
    from app.ocr import RapidOcrEngine
    frame = np.zeros((768, 1360, 3), np.uint8)
    frame[84:, :] = 255

    def engine(crop):
        assert crop.max() == 0 and crop.shape[1] > 900
        return [([(10, 10), (50, 40)], '农夫三拳', .99)], None

    title, = RapidOcrEngine(engine).recognize_title_enhanced(png(frame))
    assert title.x2 - title.x1 == 20 and 30 <= title.y1 < 60


def test_region_changed_detects_bubble():
    before = np.zeros((600, 600, 3), np.uint8)
    after = before.copy()
    after[100:130, 100:130] = 255
    assert region_changed(png(before), png(after), NormalizedRect(0, 0, 1, 1)) is True
    assert region_changed(png(before), png(before.copy()), NormalizedRect(0, 0, 1, 1)) is False
