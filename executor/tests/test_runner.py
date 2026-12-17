from __future__ import annotations

import base64

import cv2
import numpy as np
import pytest

from app.ocr_types import DEFAULT_REGIONS, OcrItem
from app.panel import Preflight, ScreenFrame
from app.runner import Runner, RunnerConfig
from app.schemas import TaskCreate
from app.store import TaskStore

INST = '6072695e63'


def png(arr):
    return cv2.imencode('.png', arr)[1].tobytes()


PHOTO = np.zeros((64, 64, 3), np.uint8)
PHOTO[:32] = (200, 130, 60)
PHOTO[:, :24, 1] = 220


def scene(draft=None, sent=None, failure=False):
    arr = np.full((768, 1360, 3), 245, np.uint8)
    if draft is not None:
        arr[640:704, 650:714] = draft
    if sent is not None:
        arr[480:544, 1000:1064] = sent
    if failure:
        arr[500:516, 970:986] = (0, 0, 240)
    return ScreenFrame(png(arr), 1360, 768, '"e"')


EMPTY = scene()
TYPED = scene(draft=30)


class FakePanel:
    instance_id = INST

    def __init__(self, on_enter=None, on_paste=None):
        self.calls: list[tuple] = []
        self.on_enter = on_enter
        self.on_paste = on_paste
        self.frame = EMPTY
        self.sent = scene(sent=30)
        self.preview = scene(draft=PHOTO)

    def preflight(self, *args, **kwargs):
        self.calls.append(('preflight',) + args)
        return Preflight((1360, 768), '微信')

    def screen(self, **kwargs):
        self.calls.append(('screen',))
        return self.frame

    def key(self, key: str):
        self.calls.append(('key', key))
        if key == 'Enter':
            self.frame = self.sent
            if self.on_enter:
                self.on_enter()

    def type_text(self, text: str):
        self.calls.append(('type', text))
        if text != '农夫三拳':
            self.frame = TYPED

    def paste_text(self, text: str):
        self.calls.append(('paste', text))
        self.frame = TYPED

    def paste_image(self, base64_data: str, mime: str):
        self.calls.append(('paste_image', mime))
        self.frame = self.preview
        if self.sent.png == scene(sent=30).png:
            self.sent = scene(sent=PHOTO)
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
        return {'title': self.title, 'search_results': self.search}

    def recognize_messages(self, png: bytes):
        if not self.message_batches:
            return []
        idx = min(self.msg_calls, len(self.message_batches) - 1)
        self.msg_calls += 1
        return self.message_batches[idx]

    def recognize_region(self, png: bytes, rect):
        if rect == DEFAULT_REGIONS.modal:
            return self.modal_items
        if rect == DEFAULT_REGIONS.input and png == TYPED.png:
            return [item('你好', .99, 650, 650)]
        return []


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


def seed(store: TaskStore, dry_run: bool = False, text: str = '你好', key: str = 'k1'):
    return store.create_task(
        TaskCreate(
            account=INST,
            contact='农夫三拳',
            kind='text',
            payload={'text': text},
            idempotencyKey=key,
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


@pytest.fixture
def db(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    return store


def test_research_and_enhanced_title_require_two_frames(db):
    seed(db, dry_run=True)
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, [item('农夫三拳12:14', .99, 653, 49)])
    crops = []

    def enhanced(png):
        crops.append(png)
        return TITLE

    ocr.recognize_title_enhanced = enhanced
    ocr.recognize_title_search = lambda png: {
        'search_results': SEARCH if panel.calls.count(('key', 'ctrl+f')) == 2 else [], 'title': ocr.title}
    assert make_runner(db, panel, ocr, search_attempts=2).run_once().state == 'verified'
    assert len(crops) >= 2


@pytest.mark.parametrize('case', ['suffix', 'unstable', 'draft', 'input', 'switch', 'preview'])
def test_no_enter_with_uncertain_preconditions(db, case):
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, TITLE, MESSAGES)
    wrong = [item('农夫三拳12:14', .99, 653, 49)]
    if case == 'preview':
        seed_image(db)
        panel.preview = scene(draft=255 - PHOTO)
    else:
        seed(db, text='您好' if case == 'input' else '你好')
    if case == 'draft':
        panel.frame = scene(draft=PHOTO)
    if case in ('switch', 'suffix', 'unstable'):
        def recognize(png):
            ocr.ts_calls += 1
            bad = case == 'suffix' or (case == 'unstable' and ocr.ts_calls >= 3) or png == TYPED.png
            return {'title': wrong if bad else TITLE, 'search_results': SEARCH}
        ocr.recognize_title_search = recognize
    result = make_runner(db, panel, ocr).run_once()
    assert result.state == 'manual'
    assert ('key', 'Enter') not in panel.calls
    if case in ('draft', 'unstable', 'suffix'):
        assert not result.send_attempted


@pytest.mark.parametrize('case', ['failure', 'residual', 'old', 'substring', 'transient', 'wrong_image', 'late'])
def test_only_observe_after_enter(db, case):
    panel = FakePanel()
    batches = MESSAGES
    if case == 'wrong_image':
        seed_image(db)
        panel.sent = scene(sent=255 - PHOTO)
    else:
        seed(db)
    if case == 'failure':
        panel.sent = scene(sent=30, failure=True)
    if case == 'residual':
        panel.sent = scene(draft=30, sent=30)
    if case == 'old':
        batches = [AFTER_MESSAGES + [item('旧', .99, 1000, 550)], AFTER_MESSAGES]
    if case == 'substring':
        batches = [[], [item('你好啊', .99, 1000, 500)]]
    if case == 'transient':
        batches = [*MESSAGES, []]
    if case == 'late':
        batches = [BEFORE_MESSAGES, *MESSAGES]
    result = make_runner(db, panel, FakeOcr(SEARCH, TITLE, batches)).run_once()
    assert result.state == ('sent' if case == 'late' else 'manual')
    observations = panel.calls[panel.calls.index(('key', 'Enter')) + 1:]
    assert 1 <= len(observations) <= 5 and set(observations) == {('screen',)}


def test_post_enter_modal_never_clicks_cancel(db):
    seed(db)
    ocr = FakeOcr(SEARCH, TITLE, MESSAGES)
    panel = FakePanel(on_enter=lambda: ocr.modal_items.extend([
        item('确定退出登录', .99, 600, 330), item('取消', .99, 720, 410)]))
    assert make_runner(db, panel, ocr).run_once().state == 'manual'
    assert panel.calls[-2:] == [('key', 'Enter'), ('screen',)]


def test_old_image_above_another_thumbnail_is_not_new(db):
    seed_image(db)
    panel = FakePanel()
    arr = cv2.imdecode(np.frombuffer(panel.preview.png, np.uint8), cv2.IMREAD_COLOR)
    arr[300:364, 1000:1064] = PHOTO
    arr[480:544, 1000:1064] = 255 - PHOTO
    panel.preview = ScreenFrame(png(arr), 1360, 768, '"old"')
    assert make_runner(db, panel, FakeOcr(SEARCH, TITLE)).run_once().state == 'manual'
    assert panel.calls.count(('key', 'Enter')) == 1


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


def test_multiline_preview_and_bubble(store):
    class Multiline(FakeOcr):
        def recognize_region(self, png, rect):
            if rect == DEFAULT_REGIONS.input and png == TYPED.png:
                return [item('你', .99, 650, 650), item('好', .99, 650, 680)]
            return []

    seed(store, text='你\r\n好')
    lines = [item('你', .99, 1000, 500), item('好', .99, 1000, 530)]
    panel = FakePanel()
    result = make_runner(store, panel, Multiline(SEARCH, TITLE, [[], lines])).run_once()
    assert result.state == 'sent'
    assert ('paste', '你\r\n好') in panel.calls


def test_duplicate_text_send_detected(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed(store, text='你好', key='dup')
    before = [item('你好', 0.99, 1000, 300)]
    after = [item('你好', 0.99, 1000, 300), item('你好', 0.99, 1000, 500)]
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, TITLE, [before, after])
    result = make_runner(store, panel, ocr).run_once()

    assert result is not None
    assert result.state == 'sent'


def test_same_text_without_new_bubble_is_manual(tmp_path):
    store = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    store.init()
    seed(store, text='你好', key='same')
    same = [item('你好', 0.99, 1000, 300)]
    panel = FakePanel()
    ocr = FakeOcr(SEARCH, TITLE, [same, same])
    result = make_runner(store, panel, ocr).run_once()

    assert result is not None
    assert result.state == 'manual'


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
            payload={'mime': 'image/png', 'base64': base64.b64encode(png(PHOTO)).decode()},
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
