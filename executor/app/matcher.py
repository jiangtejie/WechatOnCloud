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
    targets = {expected, *aliases}
    current: str | None = None
    candidates: list[ContactMatch] = []
    for item in sorted(items, key=lambda i: (i.y1, i.x1)):
        section = _section_of(item.text)
        if section:
            current = section
            continue
        if current not in allow_sections:
            continue
        if item.text in targets:
            candidates.append(ContactMatch(item.text, item.score, current, item))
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
    if not items or not all(i.score >= min_score for i in items):
        raise LowConfidence(min((i.score for i in items), default=0.0))
    actual = ''.join(i.text for i in sorted(items, key=lambda i: (i.x1, i.y1)))
    if actual not in {expected, *aliases}:
        raise TitleMismatch(actual)
    return actual


def outgoing_text(items: list[OcrItem], width: int, gap: int = 40) -> str:
    """取右侧最底部一条气泡的文本，用于发送后复核。按纵向空隙分组，避免拼进上一条消息。"""
    groups = outgoing_groups(items, width, gap)
    return ''.join(i.text for i in groups[-1]) if groups else ''


def outgoing_groups(items: list[OcrItem], width: int, gap: int = 12) -> list[list[OcrItem]]:
    if width <= 0:
        return []
    right = sorted((i for i in items if i.x1 >= width * 0.55), key=lambda i: (i.y1, i.x1))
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
    return groups


def new_outgoing(before, after, width: int, expected: str) -> list[OcrItem]:
    groups = outgoing_groups(after, width)
    if not groups or not all(i.score >= .95 for i in groups[-1]):
        return []
    if not matches_lines(groups[-1], expected):
        return []
    old = sum(matches_lines(group, expected) for group in outgoing_groups(before, width))
    new = sum(matches_lines(group, expected) for group in groups)
    return groups[-1] if new > old else []


def matches_lines(items: list[OcrItem], expected: str) -> bool:
    ordered = sorted(items, key=lambda i: (i.y1, i.x1))
    if '\n' not in expected and '\r' not in expected:
        return ''.join(i.text for i in ordered) == expected
    lines = []
    bottom = -1
    for item in ordered:
        if item.y1 >= bottom:
            lines.append('')
        lines[-1] += item.text
        bottom = max(bottom, item.y2)
    return '\n'.join(lines) == expected.replace('\r\n', '\n').replace('\r', '\n')


def right_text(items: list[OcrItem], width: int) -> str:
    """右侧文本集合（所有消息），用于发送前后对比。"""
    if width <= 0:
        return ''
    right = sorted((i for i in items if i.x1 >= width * 0.55), key=lambda i: (i.y1, i.x1))
    return ''.join(clean_row_text(i.text) for i in right)
