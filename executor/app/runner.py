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
    matches_lines,
    normalize_contact,
    new_outgoing,
    verify_title,
)
from .image_diff import failure_marker, image_matches, input_empty, region_changed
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
            self._defer(task, 'RATE_LIMITED', str(exc), exc.retry_after)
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
        for attempt in range(max(1, self.config.search_attempts)):
            self._require_lease(heartbeat)
            if attempt:
                self.store.record_step(task.id, self.worker_id, 'SEARCH_RETRY', f'attempt={attempt + 1}')
            self.panel.key('ctrl+f')
            time.sleep(self.config.step_delay * .5)
            self._require_lease(heartbeat)
            self.panel.key('ctrl+a')
            self.panel.key('BackSpace')
            self.panel.type_text(task.contact)
            time.sleep(self.config.step_delay)
            frame = self._checked_frame(task, heartbeat)
            data = self.ocr.recognize_title_search(frame.png)
            try:
                match = match_contact(data['search_results'], task.contact)
            except ContactNotFound:
                continue
            if not match.score >= .95:
                raise LowConfidence(match.score)
            break
        else:
            raise ContactNotFound('CONTACT_NOT_FOUND')
        self._step(task, 'PICKING')
        width, height = self.config.resolution
        x, y = match.click_point
        self._require_lease(heartbeat)
        self.panel.click(x / width, y / height)
        for _ in range(2):
            time.sleep(self.config.title_delay)
            self._checked_frame(task, heartbeat, verify=True)

    @staticmethod
    def _require_lease(heartbeat: Heartbeat) -> None:
        if heartbeat.lost.is_set():
            raise PreflightError('LEASE_LOST')

    def _checked_frame(self, task: Task, heartbeat: Heartbeat, *, verify=False) -> ScreenFrame:
        self._require_lease(heartbeat)
        frame = self._screen(task)
        self._check_resolution(frame)
        self._guard(frame)
        if verify:
            items = self.ocr.recognize_title_search(frame.png)['title']
            try:
                verify_title(items, task.contact)
            except (TitleMismatch, LowConfidence):
                enhanced = getattr(self.ocr, 'recognize_title_enhanced', None)
                if not enhanced:
                    raise PreflightError('TITLE_UNVERIFIED') from None
                items = enhanced(frame.png)
                try:
                    verify_title(items, task.contact)
                except (TitleMismatch, LowConfidence):
                    raise PreflightError('TITLE_UNVERIFIED') from None
                score = min(i.score for i in items)
                self.store.record_step(task.id, self.worker_id, 'TITLE_RECOVERED', f'crop=2x score={score:.3f}')
        return frame

    def _send_text(self, task: Task, heartbeat: Heartbeat) -> None:
        text = task.payload.get('text')
        if not isinstance(text, str) or not text:
            raise PreflightError('TEXT_PAYLOAD_MISSING')
        expected = normalize_contact(text)
        if not expected:
            raise PreflightError('TEXT_PAYLOAD_EMPTY')
        write = self.panel.type_text if len(text) <= 500 and '\n' not in text and '\r' not in text else self.panel.paste_text
        self._send_once(task, heartbeat, lambda: write(text), text)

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
        self._send_once(task, heartbeat, lambda: self.panel.paste_image(b64, mime), raw)

    def _blank_input(self, png: bytes) -> bool:
        return input_empty(png) and not self.ocr.recognize_region(png, DEFAULT_REGIONS.input)

    def _send_once(self, task: Task, heartbeat: Heartbeat, write: Callable, payload: str | bytes) -> None:
        self._require_lease(heartbeat)
        if task.send_attempted:
            raise SendUncertain('already attempted')
        self.panel.click(0.66, 0.88)
        time.sleep(self.config.step_delay * .3)
        before = self._checked_frame(task, heartbeat, verify=True)
        if not self._blank_input(before.png):
            raise PreflightError('DRAFT_PRESENT')
        self._require_lease(heartbeat)
        if not self.store.mark_sending(task.id, self.worker_id):
            raise PreflightError('LEASE_LOST_BEFORE_SEND')
        write()
        time.sleep(min(.3, self.config.step_delay))
        preview = self._checked_frame(task, heartbeat, verify=True).png
        if isinstance(payload, str):
            items = self.ocr.recognize_region(preview, DEFAULT_REGIONS.input)
            if not matches_lines(items, payload) or not all(i.score >= .95 for i in items) or input_empty(preview):
                raise PreflightError('TEXT_INPUT_UNVERIFIED')
        elif not image_matches(preview, payload, DEFAULT_REGIONS.input):
            raise PreflightError('IMAGE_INPUT_UNVERIFIED')
        baseline = self.ocr.recognize_messages(preview)
        self._require_lease(heartbeat)
        try:
            self.panel.key('Enter')
            self._observe_send(task, heartbeat, preview, baseline, payload)
        except Exception as exc:
            # Enter 可能已生效；包括弹窗、限流、断连在内均不得再操作或重新排队。
            raise SendUncertain('unconfirmed') from exc
        self.store.transition(task.id, self.worker_id, 'sent', 'SENT')

    def _observe_send(self, task, heartbeat, preview, baseline, payload) -> None:
        deadline = time.monotonic() + 12
        stable = 0
        width, height = self.config.resolution
        rect = DEFAULT_REGIONS.outgoing
        if isinstance(payload, bytes) and image_matches(preview, payload, rect, anywhere=True):
            raise SendUncertain('matching image already visible')
        for index in range(5):
            delay = self.config.send_delay if not index else min(.8, self.config.step_delay)
            if time.monotonic() + delay >= deadline:
                break
            time.sleep(delay)
            png = self._checked_frame(task, heartbeat, verify=True).png
            messages = self.ocr.recognize_messages(png)
            if failure_marker(png) or any('发送失败' in i.text or '重新发送' in i.text for i in messages):
                raise SendUncertain('failure marker')
            if isinstance(payload, str):
                group = new_outgoing(baseline, messages, width, payload)
                confirmed = bool(group) and region_changed(preview, png, NormalizedRect(
                    min(i.x1 for i in group) / width, min(i.y1 for i in group) / height,
                    max(i.x2 for i in group) / width, max(i.y2 for i in group) / height))
            else:
                confirmed = self.image_verifier(preview, png, rect) and image_matches(png, payload, rect)
            stable = stable + 1 if confirmed and self._blank_input(png) else 0
            self._require_lease(heartbeat)
            if stable >= 2 and time.monotonic() < deadline:
                return
        raise SendUncertain('insufficient evidence')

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

    def _defer(self, task: Task, step: str, reason: str, retry_after: float = 0) -> None:
        self.store.defer(task.id, self.worker_id, step, reason, retry_after)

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
