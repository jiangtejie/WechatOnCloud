from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OcrItem:
    text: str
    score: float
    x1: int
    y1: int
    x2: int
    y2: int

    @property
    def click_point(self) -> tuple[int, int]:
        return ((self.x1 + self.x2) // 2, (self.y1 + self.y2) // 2)


@dataclass(frozen=True)
class NormalizedRect:
    x1: float
    y1: float
    x2: float
    y2: float

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        x1 = max(0, min(width, int(self.x1 * width)))
        y1 = max(0, min(height, int(self.y1 * height)))
        x2 = max(0, min(width, int(self.x2 * width)))
        y2 = max(0, min(height, int(self.y2 * height)))
        if x2 <= x1 or y2 <= y1:
            raise ValueError('OCR 区域为空')
        return x1, y1, x2, y2


@dataclass(frozen=True)
class OcrRegions:
    # 右侧 0.82 之后是窗口按钮/图标，不能进标题 OCR，否则会被误识别成标题的一部分。
    title: NormalizedRect = NormalizedRect(0.44, 0.04, 0.82, 0.12)
    search_results: NormalizedRect = NormalizedRect(0.00, 0.06, 0.48, 0.60)
    messages: NormalizedRect = NormalizedRect(0.42, 0.12, 1.00, 0.75)
    input: NormalizedRect = NormalizedRect(0.45, 0.82, 0.98, 0.93)
    title_line: NormalizedRect = NormalizedRect(0.44, 0.04, 0.82, 0.105)
    outgoing: NormalizedRect = NormalizedRect(0.55, 0.12, 0.955, 0.75)
    modal: NormalizedRect = NormalizedRect(0.25, 0.30, 0.80, 0.70)


DEFAULT_REGIONS = OcrRegions()
