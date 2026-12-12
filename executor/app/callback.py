from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time

import httpx

from .store import TaskStore

log = logging.getLogger('woc.callback')

DEFAULT_SCHEDULE = (60, 300, 1800, 7200, 21600)  # 1m/5m/30m/2h/6h


class CallbackDispatcher:
    def __init__(
        self,
        store: TaskStore,
        secret: str,
        schedule: tuple[int, ...] = DEFAULT_SCHEDULE,
        poll_seconds: float = 5.0,
        timeout: float = 10.0,
        client: httpx.Client | None = None,
    ):
        self.store = store
        self.secret = secret
        self.schedule = schedule
        self.poll_seconds = poll_seconds
        self.client = client or httpx.Client(timeout=timeout)
        self._own_client = client is None

    def deliver_due(self, now: int | None = None, limit: int = 20) -> dict[str, int]:
        result = {'delivered': 0, 'failed': 0, 'dead': 0}
        if not self.secret:
            return result
        now = int(time.time()) if now is None else now
        for job in self.store.due_callbacks(now, limit):
            attempt = self.store.claim_callback(job.id, now)
            if attempt is None:
                continue
            body = job.payload.encode('utf-8')
            signature = hmac.new(self.secret.encode('utf-8'), body, hashlib.sha256).hexdigest()
            try:
                response = self.client.post(
                    job.url,
                    content=body,
                    headers={
                        'content-type': 'application/json',
                        'X-WOC-Signature': f'sha256={signature}',
                        'X-WOC-Task-Id': job.task_id,
                    },
                )
                if not 200 <= response.status_code < 300:
                    raise RuntimeError(f'HTTP {response.status_code}')
                self.store.mark_callback_delivered(job.id, now)
                result['delivered'] += 1
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                if attempt >= len(self.schedule) + 1:
                    self.store.mark_callback_dead(job.id, error, now)
                    result['dead'] += 1
                else:
                    delay = self.schedule[attempt - 1]
                    self.store.reschedule_callback(job.id, now + delay, error, now)
                    result['failed'] += 1
        return result

    def run_forever(self) -> None:
        log.info('callback dispatcher 启动')
        while True:
            try:
                result = self.deliver_due()
                if any(result.values()):
                    log.info('callback: %s', result)
            except Exception as exc:  # noqa: BLE001
                log.exception('callback 循环异常: %s', exc)
            time.sleep(self.poll_seconds)

    def close(self) -> None:
        if self._own_client:
            self.client.close()
