from __future__ import annotations

from .ocr_types import DEFAULT_REGIONS, OcrRegions


class DangerousModal(Exception):
    def __init__(self, text: str, cancel_point: tuple[float, float] | None):
        super().__init__(f'检测到危险模态：{text}')
        self.text = text
        self.cancel_point = cancel_point


class ModalGuard:
    """检测“退出登录”等危险确认框。只允许点“取消”；找不到取消点就转人工，绝不点确定。"""

    def __init__(self, ocr, regions: OcrRegions = DEFAULT_REGIONS):
        self.ocr = ocr
        self.regions = regions

    def check(self, png: bytes, width: int, height: int) -> None:
        items = self.ocr.recognize_region(png, self.regions.modal)
        dangerous = next(
            (i for i in items if '退出登录' in i.text and ('无法收到新消息' in i.text or '确定退出登录' in i.text)),
            None,
        )
        if not dangerous:
            return
        cancel = next((i for i in items if i.text.strip().strip('。.') == '取消'), None)
        cancel_point = None
        if cancel and width > 0 and height > 0:
            x, y = cancel.click_point
            cancel_point = (x / width, y / height)
        raise DangerousModal(dangerous.text, cancel_point)
