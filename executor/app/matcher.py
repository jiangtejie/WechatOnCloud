from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .ocr_types import OcrItem

ACTIONABLE_SECTIONS = ('contacts', 'functions')
SECTION_NAMES = {'联系人': 'contacts', '功能': 'functions', '搜索网络结果': 'network'}
ICON_PREFIX = set('Q六口?>の0 \ufeff')


def normalize_contact(value: str) -> str:
    text = unicodedata.normalize('NFKC', value).strip()
    return re.sub(r'\s+', '', text).casefold()


def clean_row_text(value: str) -> str:
    text = unicodedata.normalize('NFKC', value).strip()
    while text and text[0] in ICON_PREFIX:
        text = text[1:].lstrip()
    return re.sub(r'\s+', ' ', text).strip()


def _section_of(text: str) -> str | None:
    cleaned = clean_row_text(text)
    for label, section in SECTION_NAMES.items():
        if label in cleaned:
            return section
    return None


@dataclass(frozen=True)
class ContactMatch:
    text: str
    score: float
    section: str
    item: OcrItem

    @property
    def click_point(self) -> tuple[int, int]:
        return self.item.click_point


class ContactNotFound(Exception):
    pass


class ContactAmbiguous(Exception):
    def __init__(self, candidates: list[ContactMatch]):
        super().__init__(f'匹配到 {len(candidates)} 个联系人')
        self.candidates = candidates


class LowConfidence(Exception):
    def __init__(self, score: float):
        super().__init__(f'OCR 置信度过低：{score:.3f}')
        self.score = score


class TitleMismatch(Exception):
    def __init__(self, actual: str):
        super().__init__(f'会话标题不匹配：{actual}')
        self.actual = actual


def match_contact(
    items: list[OcrItem],
    expected: str,
    aliases: tuple[str, ...] = (),
    allow_sections: tuple[str, ...] = ACTIONABLE_SECTIONS,
) -> ContactMatch:
    targets = {normalize_contact(expected), *(normalize_contact(a) for a in aliases)}
    current: str | None = None
    candidates: list[ContactMatch] = []
    for item in sorted(items, key=lambda i: (i.y1, i.x1)):
        section = _section_of(item.text)
        if section:
            current = section
            continue
        if current not in allow_sections:
            continue
        cleaned = clean_row_text(item.text)
        if not cleaned:
            continue
        if normalize_contact(cleaned) in targets:
            candidates.append(ContactMatch(cleaned, item.score, current, item))
    if not candidates:
        raise ContactNotFound(expected)
    if len(candidates) > 1:
        raise ContactAmbiguous(candidates)
    return candidates[0]


def verify_title(
    items: list[OcrItem],
    expected: str,
    aliases: tuple[str, ...] = (),
    min_score: float = 0.95,
) -> str:
    usable = [i for i in items if i.score >= min_score]
    if not usable:
        best = max((i.score for i in items), default=0.0)
        raise LowConfidence(best)
    actual = ''.join(clean_row_text(i.text) for i in sorted(usable, key=lambda i: (i.y1, i.x1)))
    targets = {normalize_contact(expected), *(normalize_contact(a) for a in aliases)}
    if normalize_contact(actual) not in targets:
        raise TitleMismatch(actual)
    return actual


def outgoing_text(items: list[OcrItem], width: int, gap: int = 40) -> str:
    """取右侧最底部一条气泡的文本，用于发送后复核。按纵向空隙分组，避免拼进上一条消息。"""
    if width <= 0:
        return ''
    right = sorted((i for i in items if i.x1 >= width * 0.55), key=lambda i: (i.y1, i.x1))
    if not right:
        return ''
    groups: list[list[OcrItem]] = []
    current: list[OcrItem] = []
    bottom = 0
    for item in right:
        if current and item.y1 - bottom > gap:
            groups.append(current)
            current = []
        current.append(item)
        bottom = max(bottom, item.y2)
    if current:
        groups.append(current)
    last = groups[-1]
    return ''.join(clean_row_text(i.text) for i in sorted(last, key=lambda i: (i.y1, i.x1)))


def right_text(items: list[OcrItem], width: int) -> str:
    """右侧文本集合（所有消息），用于发送前后对比。"""
    if width <= 0:
        return ''
    right = sorted((i for i in items if i.x1 >= width * 0.55), key=lambda i: (i.y1, i.x1))
    return ''.join(clean_row_text(i.text) for i in right)
