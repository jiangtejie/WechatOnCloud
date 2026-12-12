from __future__ import annotations

import base64

import pytest

from app.ocr_types import OcrItem
from app.panel import Preflight, ScreenFrame
from app.runner import Runner, RunnerConfig
from app.schemas import TaskCreate
from app.store import TaskStore

INST = '6072695e63'


class FakePanel:
    instance_id = INST

    def __init__(self, on_enter=None, on_paste=None):
        self.calls: list[tuple] = []
        self.on_enter = on_enter
        self.on_paste = on_paste
        self.frame = ScreenFrame(b'\x89PNG\r\n\x1a\n', 1360, 768, '"e"')

    def preflight(self, *args, **kwargs):
        self.calls.append(('preflight',) + args)
        return Preflight((1360, 768), '微信')

    def screen(self, **kwargs):
        self.calls.append(('screen',))
        return self.frame

    def key(self, key: str):
        self.calls.append(('key', key))
        if key == 'Enter' and self.on_enter:
            self.on_enter()

    def type_text(self, text: str):
        self.calls.append(('type', text))

    def paste_text(self, text: str):
        self.calls.append(('paste', text))

    def paste_image(self, base64_data: str, mime: str):
        self.calls.append(('paste_image', mime))
        if self.on_paste:
            self.on_paste()

    def click(self, x: float, y: float, button: str = 'left'):
        self.calls.append(('click', x, y))


class FakeOcr:
    def __init__(self, search, title, messages=None, modal=None):
        self.search = search
        self.title = title
        self.message_batches = messages or []
        self.modal_items = modal or []
        self.ts_calls = 0
        self.msg_calls = 0

    def recognize_title_search(self, png: bytes):
        self.ts_calls += 1
        if self.ts_calls == 1:
            return {'title': [], 'search_results': self.search}
        return {'title': self.title, 'search_results': []}

    def recognize_messages(self, png: bytes):
        if not self.message_batches:
            return []
        idx = min(self.msg_calls, len(self.message_batches) - 1)
        self.msg_calls += 1
        return self.message_batches[idx]

    def recognize_region(self, png: bytes, rect):
        return self.modal_items


def item(text, score, x1, y1, x2=None, y2=None):
    return OcrItem(text, score, x1, y1, x2 if x2 is not None else x1 + 80, y2 if y2 is not None else y1 + 24)


SEARCH = [
    item('联系人', 1.0, 80, 76),
    item('农夫三拳', 0.996, 125, 122),
    item('搜索网络结果', 0.991, 82, 173),
    item('Q农夫三拳', 0.966, 83, 207),
]
TITLE = [item('农夫三拳', 0.997, 653, 49)]
BEFORE_MESSAGES = [item('上一条', 0.99, 1000, 300)]
AFTER_MESSAGES = [
    item('上一条', 0.99, 1000, 300),
    item('你好', 0.99, 1000, 500),
]
MESSAGES = [BEFORE_MESSAGES, AFTER_MESSAGES]


def seed(store: TaskStore, dry_run: bool = False):
    return store.create_task(
        TaskCreate(
            account=INST,
            contact='农夫三拳',
            kind='text',
            payload={'text': '你好'},
            idempotencyKey='k1',
            dryRun=dry_run,
        )
    )


def make_runner(store, panel, ocr, **overrides):
    cfg = RunnerConfig(
        search_attempts=overrides.get('search_attempts', 1),
        step_delay=0,
        title_delay=0,
        send_delay=0,
        heartbeat_seconds=60,
        poll_seconds=0,
    )
    return Runner(store, panel, ocr, 'w1', cfg, image_verifier=overrides.get('image_verifier'))


def test_happy_path_sends_with_write_ahead(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    task = seed(store)

    seen = {'send_attempted': None}

    def on_enter():
        seen['send_attempted'] = store.get_task(task.id).send_attempted

    panel = FakePanel(on_enter=on_enter)
    ocr = FakeOcr(SEARCH, TITLE, MESSAGES)
    result = make_runner(store, panel, ocr).run_once()

    assert result is not None
    assert result.state == 'sent'
    assert result.send_attempted is True
    assert seen['send_attempted'] is True
    assert ('key', 'ctrl+f') in panel.calls
    assert ('type', '农夫三拳') in panel.calls
    assert ('type', '你好') in panel.calls
    assert ('click', 0.66, 0.88) in panel.calls
    assert ('key', 'Enter') in panel.calls
    assert ('key', 'Escape') not in panel.calls


def test_dry_run_stops_verified(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed(store, dry_run=True)
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, TITLE, MESSAGES)
    result = make_runner(store, panel, ocr).run_once()

    assert result is not None
    assert result.state == 'verified'
    assert ('key', 'Enter') not in panel.calls
    assert ('type', '你好') not in panel.calls
    assert ('paste', '你好') not in panel.calls


def test_title_mismatch_manual_no_send(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed(store)
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, [item('文件传输助手', 1.0, 653, 49)], MESSAGES)
    result = make_runner(store, panel, ocr).run_once()

    assert result is not None
    assert result.state == 'manual'
    assert ('key', 'Enter') not in panel.calls
    assert ('type', '你好') not in panel.calls


def test_contact_not_found_manual(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed(store)
    panel = FakePanel()
    ocr = FakeOcr([], [])
    result = make_runner(store, panel, ocr).run_once()

    assert result is not None
    assert result.state == 'manual'
    assert ('key', 'Enter') not in panel.calls


def test_dangerous_logout_modal_cancels_and_manual(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed(store)
    panel = FakePanel()
    modal = [
        item('退出登录后将无法收到新消息，确定退出登录？', 0.99, 600, 330, 850, 380),
        item('取消', 0.99, 718, 412, 833, 437),
    ]
    ocr = FakeOcr(SEARCH, TITLE, MESSAGES, modal=modal)
    result = make_runner(store, panel, ocr).run_once()

    assert result is not None
    assert result.state == 'manual'
    assert ('key', 'ctrl+f') not in panel.calls
    assert ('key', 'Enter') not in panel.calls
    cancel_clicks = [c for c in panel.calls if c[0] == 'click' and abs(c[1] - 775 / 1360) < 0.02]
    assert cancel_clicks


def seed_image(store: TaskStore, dry_run: bool = False):
    return store.create_task(
        TaskCreate(
            account=INST,
            contact='农夫三拳',
            kind='image',
            payload={'mime': 'image/png', 'base64': base64.b64encode(b'fake-image').decode()},
            idempotencyKey='img1',
            dryRun=dry_run,
        )
    )


def test_image_send_with_write_ahead(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    task = seed_image(store)
    seen = {'send_attempted': None}

    def on_paste():
        seen['send_attempted'] = store.get_task(task.id).send_attempted

    panel = FakePanel(on_paste=on_paste)
    ocr = FakeOcr(SEARCH, TITLE)
    result = make_runner(store, panel, ocr, image_verifier=lambda a, b, r: True).run_once()

    assert result is not None
    assert result.state == 'sent'
    assert result.send_attempted is True
    assert seen['send_attempted'] is True
    assert ('paste_image', 'image/png') in panel.calls
    assert ('key', 'Enter') in panel.calls
    assert ('key', 'Escape') not in panel.calls


def test_image_dry_run_stops_verified(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed_image(store, dry_run=True)
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, TITLE)
    result = make_runner(store, panel, ocr, image_verifier=lambda a, b, r: True).run_once()

    assert result is not None
    assert result.state == 'verified'
    assert ('paste_image', 'image/png') not in panel.calls
    assert ('key', 'Enter') not in panel.calls


def test_image_verification_failure_manual(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed_image(store)
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, TITLE)
    result = make_runner(store, panel, ocr, image_verifier=lambda a, b, r: False).run_once()

    assert result is not None
    assert result.state == 'manual'
    assert result.send_attempted is True
    assert ('key', 'Enter') in panel.calls
