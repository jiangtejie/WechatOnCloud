from __future__ import annotations

import pytest

from app.modal import DangerousModal, ModalGuard
from app.ocr_types import OcrItem


class FakeOcr:
    def __init__(self, items):
        self.items = items

    def recognize_region(self, png, rect):
        return self.items


def modal_items(with_cancel=True):
    items = [OcrItem('退出登录后将无法收到新消息，确定退出登录？', 0.99, 600, 330, 850, 380)]
    if with_cancel:
        items.append(OcrItem('取消', 0.99, 718, 412, 833, 437))
    return items


def test_detects_logout_and_cancel_point():
    with pytest.raises(DangerousModal) as ei:
        ModalGuard(FakeOcr(modal_items())).check(b'png', 1360, 768)
    assert ei.value.cancel_point is not None
    assert abs(ei.value.cancel_point[0] - 775 / 1360) < 0.01


def test_no_modal():
    ModalGuard(FakeOcr([OcrItem('你好', 0.99, 700, 300, 800, 330)])).check(b'png', 1360, 768)


def test_modal_without_cancel_still_raises():
    with pytest.raises(DangerousModal) as ei:
        ModalGuard(FakeOcr(modal_items(with_cancel=False))).check(b'png', 1360, 768)
    assert ei.value.cancel_point is None
