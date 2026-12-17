from __future__ import annotations

import pytest

from app.matcher import (
    ContactAmbiguous,
    ContactNotFound,
    LowConfidence,
    TitleMismatch,
    match_contact,
    verify_title,
)
from app.ocr_types import OcrItem


def item(text: str, score: float, x1: int, y1: int, x2: int | None = None, y2: int | None = None) -> OcrItem:
    return OcrItem(text, score, x1, y1, x2 if x2 is not None else x1 + 80, y2 if y2 is not None else y1 + 24)


SEARCH_FARMER = [
    item('联系人', 1.0, 80, 76),
    item('农夫三拳', 0.996, 125, 122),
    item('搜索网络结果', 0.991, 82, 173),
    item('Q农夫三拳', 0.966, 83, 207),
    item('Q农夫三拳有点疼', 0.983, 83, 241),
]

SEARCH_FILEHELPER = [
    item('搜索网络结果', 0.997, 83, 80),
    item('Q文件传输助手', 0.978, 82, 111),
    item('Q文件传输助手打开', 0.995, 82, 145),
    item('功能', 1.0, 82, 282),
    item('文件传输助手', 1.0, 128, 328),
]


def test_match_contact_uses_contacts_section_not_network():
    match = match_contact(SEARCH_FARMER, '农夫三拳')
    assert match.section == 'contacts'
    assert match.item.y1 == 122
    assert match.click_point == (165, 134)


def test_match_contact_uses_functions_section():
    match = match_contact(SEARCH_FILEHELPER, '文件传输助手')
    assert match.section == 'functions'
    assert match.item.y1 == 328


def test_match_contact_never_uses_network_results():
    with pytest.raises(ContactNotFound):
        match_contact(SEARCH_FILEHELPER, '文件传输助手打开')


def test_match_contact_ambiguous():
    items = [
        item('联系人', 1.0, 80, 76),
        item('同名', 0.99, 125, 122),
        item('同名', 0.98, 125, 160),
    ]
    with pytest.raises(ContactAmbiguous) as ei:
        match_contact(items, '同名')
    assert len(ei.value.candidates) == 2


def test_verify_title_exact_alias_and_failure():
    title = [item('农夫三拳', 0.997, 653, 47)]
    assert verify_title(title, '农夫三拳') == '农夫三拳'
    assert verify_title(title, '别名', aliases=('农夫三拳',)) == '农夫三拳'
    with pytest.raises(TitleMismatch):
        verify_title([item('文件传输助手', 1.0, 653, 47)], '农夫三拳')


@pytest.mark.parametrize('extra', ['12:14', '分店'])
def test_title_never_discards_suffix(extra):
    with pytest.raises((TitleMismatch, LowConfidence)):
        verify_title([item('农夫三拳', .99, 653, 47), item(extra, .5, 740, 47)], '农夫三拳')
    with pytest.raises(TitleMismatch):
        verify_title([item('农夫三拳' + extra, .99, 653, 47)], '农夫三拳')


def test_verify_title_low_confidence():
    with pytest.raises(LowConfidence):
        verify_title([item('农夫三拳', 0.90, 653, 47)], '农夫三拳')


def test_verify_title_joins_multiple_boxes():
    items = [item('农夫', 0.99, 653, 47), item('三拳', 0.99, 700, 47)]
    assert verify_title(items, '农夫三拳') == '农夫三拳'


def test_outgoing_text_picks_right_bottom_bubble():
    from app.matcher import outgoing_text

    items = [
        item('在吗', 0.99, 700, 200),
        item('旧消息', 0.99, 1000, 300),
        item('你好', 0.99, 1000, 500),
    ]
    assert outgoing_text(items, 1360) == '你好'


def test_outgoing_text_groups_close_bubbles():
    from app.matcher import outgoing_text

    items = [
        item('上一条', 0.99, 1000, 300),
        item('第一条', 0.99, 1000, 500),
        item('第二条', 0.99, 1000, 520),
    ]
    assert outgoing_text(items, 1360) == '第一条第二条'
