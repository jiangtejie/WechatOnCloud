from __future__ import annotations

import base64
import binascii
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from .matcher import (
    ContactAmbiguous,
    ContactNotFound,
    LowConfidence,
    TitleMismatch,
    match_contact,
    normalize_contact,
    right_text,
    verify_title,
)
from .image_diff import region_changed
from .modal import DangerousModal, ModalGuard
from .ocr_types import DEFAULT_REGIONS, NormalizedRect
from .panel import (
    HumanViewerActive,
    InstanceNotRunning,
    PanelClient,
    PreflightError,
    RateLimited,
    ScreenFrame,
)
from .store import Task, TaskStore

log = logging.getLogger('woc.runner')


class SendUncertain(Exception):
    def __init__(self, actual: str):
        super().__init__(f'发送结果不确定：最后右侧气泡为「{actual}」')
        self.actual = actual


@dataclass
class RunnerConfig:
    resolution: tuple[int, int] = (1360, 768)
    search_attempts: int = 3
    step_delay: float = 0.8
    title_delay: float = 0.8
    send_delay: float = 1.2
    poll_seconds: float = 2.0
    heartbeat_seconds: int = 15


class Heartbeat:
    def __init__(self, store: TaskStore, task_id: str, worker_id: str, interval: int, lease_seconds: int = 60):
        self.store = store
        self.task_id = task_id
        self.worker_id = worker_id
        self.interval = max(1, interval)
        self.lease_seconds = lease_seconds
        self.lost = threading.Event()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                if not self.store.heartbeat(self.task_id, self.worker_id, self.lease_seconds):
                    self.lost.set()
                    return
            except Exception as exc:  # noqa: BLE001
                log.warning('heartbeat 失败: %s', exc)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)


class PanelLike(Protocol):
    instance_id: str

    def preflight(self, width: int = 1360, height: int = 768) -> Any: ...
    def screen(self, **kwargs: Any) -> ScreenFrame | None: ...
    def key(self, key: str) -> Any: ...
    def type_text(self, text: str) -> Any: ...
    def paste_text(self, text: str) -> Any: ...
    def paste_image(self, base64_data: str, mime: str) -> Any: ...
    def click(self, x: float, y: float, button: str = 'left') -> Any: ...


class OcrLike(Protocol):
    def recognize_title_search(self, png: bytes) -> dict[str, list]: ...
    def recognize_messages(self, png: bytes) -> list: ...
    def recognize_region(self, png: bytes, rect: Any) -> list: ...


class Runner:
    def __init__(
        self,
        store: TaskStore,
        panel: PanelLike,
        ocr: OcrLike,
        worker_id: str,
        config: RunnerConfig | None = None,
        image_verifier: Callable[[bytes, bytes, NormalizedRect], bool] | None = None,
    ):
        self.store = store
        self.panel = panel
        self.ocr = ocr
        self.worker_id = worker_id
        self.config = config or RunnerConfig()
        self.instance_id = getattr(panel, 'instance_id', '')
        self.modal = ModalGuard(ocr)
        self.image_verifier: Callable[[bytes, bytes, NormalizedRect], bool] = image_verifier or region_changed

    def run_once(self) -> Task | None:
        self.store.expire_leases()
        task = self.store.lease_next(self.worker_id, lease_seconds=60, account=self.instance_id or None)
        if not task:
            return None
        heartbeat = Heartbeat(self.store, task.id, self.worker_id, self.config.heartbeat_seconds)
        heartbeat.start()
        try:
            self._execute(task, heartbeat)
        except DangerousModal as exc:
            if exc.cancel_point:
                try:
                    self.panel.click(*exc.cancel_point)
                except Exception:  # noqa: BLE001
                    pass
            self._manual(task, 'MODAL', f'DANGEROUS_MODAL:{exc.text[:80]}')
        except (ContactNotFound, ContactAmbiguous, TitleMismatch, LowConfidence, PreflightError) as exc:
            self._manual(task, 'MANUAL', str(exc))
        except HumanViewerActive as exc:
            self._defer(task, 'HUMAN_OCCUPIED', str(exc))
        except RateLimited as exc:
            self._defer(task, 'RATE_LIMITED', str(exc))
        except InstanceNotRunning as exc:
            self._defer(task, 'INSTANCE_OFFLINE', str(exc))
        except SendUncertain as exc:
            self._manual(task, 'SENDING', 'SEND_RESULT_UNCERTAIN', str(exc))
        except Exception as exc:  # noqa: BLE001
            self._retry_or_manual(task, 'ERROR', str(exc))
        finally:
            heartbeat.stop()
        return self.store.get_task(task.id)

    def run_forever(self) -> None:
        log.info('worker %s 启动，分辨率 %s', self.worker_id, self.config.resolution)
        while True:
            try:
                task = self.run_once()
                if task:
                    log.info('task %s → %s', task.id, task.state)
            except Exception as exc:  # noqa: BLE001
                log.exception('worker 循环异常: %s', exc)
            time.sleep(self.config.poll_seconds)

    def _execute(self, task: Task, heartbeat: Heartbeat) -> None:
        if task.kind not in ('text', 'image'):
            raise PreflightError(f'不支持的 kind：{task.kind}')
        if self.instance_id and task.account != self.instance_id:
            raise PreflightError(f'账号不匹配：task={task.account} panel={self.instance_id}')
        if heartbeat.lost.is_set():
            raise PreflightError('LEASE_LOST')
        self._step(task, 'PREFLIGHT')
        self.panel.preflight(*self.config.resolution)
        initial = self._screen(task)
        self._check_resolution(initial)
        self._guard(initial)

        self._step(task, 'SEARCHING')
        self._search_and_open(task, heartbeat)

        self._step(task, 'VERIFIED')
        if task.dry_run:
            self.store.transition(task.id, self.worker_id, 'verified', 'VERIFIED_DRY_RUN')
            return
        if task.kind == 'text':
            self._send_text(task, heartbeat)
        else:
            self._send_image(task, heartbeat)

    def _search_and_open(self, task: Task, heartbeat: Heartbeat) -> None:
        self.panel.key('ctrl+f')
        time.sleep(self.config.step_delay * 0.5)
        self.panel.key('ctrl+a')
        self.panel.key('BackSpace')
        self.panel.type_text(task.contact)

        match = None
        frame: ScreenFrame | None = None
        for _ in range(max(1, self.config.search_attempts)):
            if heartbeat.lost.is_set():
                raise PreflightError('LEASE_LOST')
            time.sleep(self.config.step_delay)
            frame = self._screen(task)
            self._check_resolution(frame)
            self._guard(frame)
            data = self.ocr.recognize_title_search(frame.png)
            try:
                match = match_contact(data['search_results'], task.contact)
                break
            except ContactNotFound:
                match = None
                continue
        if match is None or frame is None:
            raise ContactNotFound(task.contact)
        self._step(task, 'PICKING')
        width = frame.width or self.config.resolution[0]
        height = frame.height or self.config.resolution[1]
        x, y = match.click_point
        self.panel.click(x / width, y / height)

        time.sleep(self.config.title_delay)
        title_frame = self._screen(task)
        self._check_resolution(title_frame)
        self._guard(title_frame)
        data = self.ocr.recognize_title_search(title_frame.png)
        verify_title(data['title'], task.contact, min_score=0.95)

    def _send_text(self, task: Task, heartbeat: Heartbeat) -> None:
        text = task.payload.get('text')
        if not isinstance(text, str) or not text:
            raise PreflightError('TEXT_PAYLOAD_MISSING')
        if heartbeat.lost.is_set():
            raise PreflightError('LEASE_LOST')

        # 聚焦消息输入框；先安一枪模态守卫，再写前日志。
        self.panel.click(0.66, 0.88)
        time.sleep(self.config.step_delay * 0.3)
        send_frame = self._screen(task)
        self._check_resolution(send_frame)
        self._guard(send_frame)
        before_messages = self.ocr.recognize_messages(send_frame.png)
        if not self.store.mark_sending(task.id, self.worker_id):
            raise PreflightError('LEASE_LOST_BEFORE_SEND')

        if len(text) <= 500:
            self.panel.type_text(text)
        else:
            self.panel.paste_text(text)
        time.sleep(0.3)
        post_paste = self._screen(task)
        self._check_resolution(post_paste)
        self._guard(post_paste)
        if heartbeat.lost.is_set():
            raise SendUncertain('lease lost after send_attempted')
        self.panel.key('Enter')
        time.sleep(self.config.send_delay)

        verify_frame = self._screen(task)
        self._check_resolution(verify_frame)
        width = verify_frame.width or self.config.resolution[0]
        after_messages = self.ocr.recognize_messages(verify_frame.png)
        expected = normalize_contact(text)
        before_text = normalize_contact(right_text(before_messages, width))
        after_text = normalize_contact(right_text(after_messages, width))
        if expected not in after_text or expected in before_text:
            raise SendUncertain(after_text)
        self.store.transition(task.id, self.worker_id, 'sent', 'SENT')

    def _send_image(self, task: Task, heartbeat: Heartbeat) -> None:
        mime = task.payload.get('mime')
        b64 = task.payload.get('base64')
        if mime not in ('image/png', 'image/jpeg') or not isinstance(b64, str) or not b64:
            raise PreflightError('IMAGE_PAYLOAD_INVALID')
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise PreflightError('IMAGE_BASE64_INVALID') from exc
        if not (1 <= len(raw) <= 1_000_000):
            raise PreflightError('IMAGE_TOO_LARGE')
        if heartbeat.lost.is_set():
            raise PreflightError('LEASE_LOST')

        self.panel.click(0.66, 0.88)
        time.sleep(self.config.step_delay * 0.3)
        before = self._screen(task)
        self._check_resolution(before)
        self._guard(before)
        if not self.store.mark_sending(task.id, self.worker_id):
            raise PreflightError('LEASE_LOST_BEFORE_SEND')
        self.panel.paste_image(b64, mime)
        time.sleep(0.3)
        post_paste = self._screen(task)
        self._check_resolution(post_paste)
        self._guard(post_paste)
        if heartbeat.lost.is_set():
            raise SendUncertain('lease lost after send_attempted')
        self.panel.key('Enter')
        time.sleep(self.config.send_delay)

        after = self._screen(task)
        if (after.width, after.height) != (before.width, before.height):
            raise SendUncertain('resolution changed during image send')
        changed = self.image_verifier(before.png, after.png, DEFAULT_REGIONS.messages)
        if not changed:
            time.sleep(0.8)
            after = self._screen(task)
            changed = self.image_verifier(before.png, after.png, DEFAULT_REGIONS.messages)
        if not changed:
            raise SendUncertain('image bubble not detected')
        self.store.transition(task.id, self.worker_id, 'sent', 'SENT')

    def _check_resolution(self, frame: ScreenFrame) -> None:
        if frame.width and frame.height and (frame.width, frame.height) != self.config.resolution:
            raise PreflightError(f'分辨率在任务中变化：{frame.width}x{frame.height}')

    def _screen(self, task: Task) -> ScreenFrame:
        frame = self.panel.screen()
        if frame is None:
            raise PreflightError('截图返回 304，缺少画面')
        return frame

    def _guard(self, frame: ScreenFrame) -> None:
        width = frame.width or self.config.resolution[0]
        height = frame.height or self.config.resolution[1]
        self.modal.check(frame.png, width, height)

    def _step(self, task: Task, step: str) -> None:
        self.store.set_step(task.id, self.worker_id, step)

    def _manual(self, task: Task, step: str, reason: str, detail: str | None = None) -> None:
        current = self.store.get_task(task.id)
        if not current or current.state != 'running':
            return
        if not self.store.transition(task.id, self.worker_id, 'manual', step, reason):
            log.warning('task %s 转 manual 失败', task.id)

    def _defer(self, task: Task, step: str, reason: str) -> None:
        self._retry_or_manual(task, step, reason)

    def _retry_or_manual(self, task: Task, step: str, reason: str) -> None:
        current = self.store.get_task(task.id)
        if not current or current.state != 'running':
            return
        if current.send_attempted:
            self._manual(task, 'SENDING', f'SEND_ATTEMPTED:{reason}')
            return
        if current.attempts >= self.store.max_attempts:
            self._manual(task, step, f'MAX_ATTEMPTS:{reason}')
            return
        self.store.transition(task.id, self.worker_id, 'pending', step, reason)
