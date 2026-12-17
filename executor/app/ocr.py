from __future__ import annotations

import threading
from typing import Any

from .ocr_types import DEFAULT_REGIONS, NormalizedRect, OcrItem, OcrRegions


class OcrError(Exception):
    pass


class RapidOcrEngine:
    """RapidOCR 的薄封装。只识别标题条/搜索结果/消息区，减少延迟与误识别。"""

    def __init__(self, engine: Any | None = None):
        if engine is None:
            from rapidocr_onnxruntime import RapidOCR

            engine = RapidOCR()
        self._engine = engine
        self._lock = threading.Lock()

    def recognize_title_enhanced(self, png: bytes) -> list[OcrItem]:
        return self.recognize_region(png, DEFAULT_REGIONS.title_line, scale=2)

    def recognize_region(self, png: bytes, rect: NormalizedRect, scale: int = 1) -> list[OcrItem]:
        import cv2
        import numpy as np

        arr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
        if arr is None:
            raise OcrError('PNG 解码失败')
        height, width = arr.shape[:2]
        x1, y1, x2, y2 = rect.to_pixels(width, height)
        crop = arr[y1:y2, x1:x2]
        if scale != 1:
            gray = cv2.equalizeHist(cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY))
            crop = cv2.resize(cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR), None, fx=scale, fy=scale)
        with self._lock:
            result, _ = self._engine(crop)
        items: list[OcrItem] = []
        for box, text, score in result or []:
            xs = [float(p[0]) / scale for p in box]
            ys = [float(p[1]) / scale for p in box]
            items.append(
                OcrItem(
                    text=str(text),
                    score=float(score),
                    x1=int(min(xs)) + x1,
                    y1=int(min(ys)) + y1,
                    x2=int(max(xs)) + x1,
                    y2=int(max(ys)) + y1,
                )
            )
        return items

    def recognize_title_search(self, png: bytes, regions: OcrRegions = DEFAULT_REGIONS) -> dict[str, list[OcrItem]]:
        return {
            'title': self.recognize_region(png, regions.title),
            'search_results': self.recognize_region(png, regions.search_results),
        }

    def recognize_messages(self, png: bytes, regions: OcrRegions = DEFAULT_REGIONS) -> list[OcrItem]:
        return self.recognize_region(png, regions.messages)

    def recognize_all(self, png: bytes, regions: OcrRegions = DEFAULT_REGIONS) -> dict[str, list[OcrItem]]:
        return {
            **self.recognize_title_search(png, regions),
            'messages': self.recognize_region(png, regions.messages),
        }
