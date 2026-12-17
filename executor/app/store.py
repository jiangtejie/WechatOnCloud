from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .db import connect, init_db
from .schemas import TaskCreate

TERMINAL_STATES = {'verified', 'sent', 'failed', 'manual', 'cancelled'}


@dataclass
class Task:
    id: str
    idempotency_key: str
    account: str
    contact: str
    contact_norm: str
    kind: str
    payload: dict[str, Any]
    state: str
    dry_run: bool
    attempts: int
    wait_count: int
    next_attempt_at: int | None
    wait_deadline: int | None
    original_failure: str | None
    failure_step: str | None
    lease_until: int | None
    worker_id: str | None
    last_step: str | None
    fail_reason: str | None
    send_attempted: bool
    callback_url: str | None
    created_at: int
    updated_at: int


@dataclass
class CallbackJob:
    id: int
    task_id: str
    url: str
    payload: str
    state: str
    attempts: int
    next_at: int
    last_error: str | None
    created_at: int
    updated_at: int


class DuplicateTask(Exception):
    def __init__(self, task_id: str):
        super().__init__('duplicate idempotency key')
        self.task_id = task_id


class Conflict(Exception):
    pass


def _row_to_task(row: sqlite3.Row) -> Task:
    return Task(
        id=row['id'],
        idempotency_key=row['idempotency_key'],
        account=row['account'],
        contact=row['contact'],
        contact_norm=row['contact_norm'],
        kind=row['kind'],
        payload=json.loads(row['payload']),
        state=row['state'],
        dry_run=bool(row['dry_run']),
        attempts=row['attempts'],
        wait_count=row['wait_count'],
        next_attempt_at=row['next_attempt_at'],
        wait_deadline=row['wait_deadline'],
        original_failure=row['original_failure'],
        failure_step=row['failure_step'],
        lease_until=row['lease_until'],
        worker_id=row['worker_id'],
        last_step=row['last_step'],
        fail_reason=row['fail_reason'],
        send_attempted=bool(row['send_attempted']),
        callback_url=row['callback_url'],
        created_at=row['created_at'],
        updated_at=row['updated_at'],
    )


class TaskStore:
    def __init__(self, db_path: Path | str, max_attempts: int = 3):
        self.db_path = Path(db_path)
        self.max_attempts = max_attempts

    def init(self) -> None:
        init_db(self.db_path)

    def _conn(self) -> sqlite3.Connection:
        return connect(self.db_path)

    @staticmethod
    def _event(conn: sqlite3.Connection, task_id: str, step: str, level: str = 'info', detail: str | None = None) -> None:
        conn.execute(
            'INSERT INTO task_events(task_id, step, level, detail, created_at) VALUES (?,?,?,?,?)',
            (task_id, step, level, detail, int(time.time())),
        )

    @staticmethod
    def _enqueue_callback(
        conn: sqlite3.Connection,
        task_id: str,
        url: str,
        state: str,
        last_step: str,
        fail_reason: str | None,
        now: int,
    ) -> None:
        payload = json.dumps(
            {
                'taskId': task_id,
                'state': state,
                'lastStep': last_step,
                'failReason': fail_reason,
                'eventsUrl': f'/tasks/{task_id}',
            },
            ensure_ascii=False,
            separators=(',', ':'),
        )
        conn.execute(
            """INSERT INTO callback_jobs(task_id, url, payload, state, attempts, next_at, created_at, updated_at)
               VALUES (?,?,?, 'pending', 0, ?, ?, ?)""",
            (task_id, url, payload, now, now, now),
        )

    def create_task(self, req: TaskCreate) -> Task:
        now = int(time.time())
        task_id = uuid.uuid4().hex
        payload = json.dumps(req.payload, ensure_ascii=False, separators=(',', ':'))
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute(
                '''INSERT INTO tasks(
                     id, idempotency_key, account, contact, contact_norm, kind, payload, state,
                     dry_run, callback_url, created_at, updated_at
                   ) VALUES (?,?,?,?,?,?,?, 'pending', ?, ?, ?, ?)''',
                (
                    task_id,
                    req.idempotency_key,
                    req.account,
                    req.contact,
                    req.contact_norm,
                    req.kind,
                    payload,
                    1 if req.dry_run else 0,
                    req.callback_url,
                    now,
                    now,
                ),
            )
            self._event(conn, task_id, 'CREATED', detail=req.idempotency_key)
            conn.execute('COMMIT')
        except sqlite3.IntegrityError:
            conn.execute('ROLLBACK')
            existing = conn.execute(
                'SELECT id FROM tasks WHERE account=? AND idempotency_key=?',
                (req.account, req.idempotency_key),
            ).fetchone()
            raise DuplicateTask(existing['id'] if existing else '') from None
        finally:
            conn.close()
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: str) -> Task | None:
        conn = self._conn()
        try:
            row = conn.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
            return _row_to_task(row) if row else None
        finally:
            conn.close()

    def list_tasks(
        self,
        state: str | None = None,
        account: str | None = None,
        limit: int = 50,
        order: str = 'asc',
    ) -> list[Task]:
        limit = min(max(int(limit), 1), 200)
        clauses: list[str] = []
        args: list[Any] = []
        if state:
            clauses.append('state=?')
            args.append(state)
        if account:
            clauses.append('account=?')
            args.append(account)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ''
        order_by = 'updated_at DESC, id DESC' if order == 'desc' else 'created_at ASC, id ASC'
        conn = self._conn()
        try:
            rows = conn.execute(
                f'SELECT * FROM tasks {where} ORDER BY {order_by} LIMIT ?',
                (*args, limit),
            ).fetchall()
            return [_row_to_task(r) for r in rows]
        finally:
            conn.close()

    def cancel_task(self, task_id: str) -> Task:
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT state, callback_url FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not row:
                conn.execute('ROLLBACK')
                raise LookupError(task_id)
            if row['state'] != 'pending':
                conn.execute('ROLLBACK')
                raise Conflict(f'只能取消 pending，当前 {row["state"]}')
            now = int(time.time())
            conn.execute(
                """UPDATE tasks SET state='cancelled', last_step='CANCELLED', next_attempt_at=NULL,
                   wait_deadline=NULL, fail_reason=NULL, updated_at=? WHERE id=?""",
                (now, task_id),
            )
            self._event(conn, task_id, 'CANCELLED')
            if row['callback_url']:
                self._enqueue_callback(conn, task_id, row['callback_url'], 'cancelled', 'CANCELLED', None, now)
            conn.execute('COMMIT')
        finally:
            conn.close()
        task = self.get_task(task_id)
        assert task is not None
        return task

    def record_step(self, task_id: str, worker_id: str, step: str, detail: str) -> bool:
        conn = self._conn()
        try:
            cur = conn.execute('''INSERT INTO task_events(task_id,step,level,detail,created_at)
                SELECT id,?,'info',?,? FROM tasks WHERE id=? AND state='running' AND worker_id=?''',
                (step, detail, int(time.time()), task_id, worker_id))
            return cur.rowcount == 1
        finally:
            conn.close()

    def defer(self, task_id: str, worker_id: str, step: str, reason: str, retry_after: float = 0) -> bool:
        return self.transition(task_id, worker_id, 'pending', step, reason, retry_after=retry_after)

    def _expire_waits(self, conn: sqlite3.Connection, now: int) -> None:
        rows = conn.execute("""SELECT id, fail_reason, callback_url FROM tasks
            WHERE state='pending' AND wait_deadline <= ?""", (now,)).fetchall()
        for row in rows:
            reason = f"WAIT_TIMEOUT:{row['fail_reason']}"
            conn.execute("""UPDATE tasks SET state='manual', failure_step=last_step, last_step='WAIT_TIMEOUT',
                fail_reason=?, original_failure=?, next_attempt_at=NULL, wait_deadline=NULL, updated_at=?
                WHERE id=?""", (reason, reason, now, row['id']))
            self._event(conn, row['id'], 'MANUAL', 'warn', reason)
            if row['callback_url']:
                self._enqueue_callback(conn, row['id'], row['callback_url'], 'manual', 'WAIT_TIMEOUT', reason, now)

    def lease_next(
        self,
        worker_id: str,
        lease_seconds: int = 60,
        now: int | None = None,
        account: str | None = None,
    ) -> Task | None:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            self._expire_waits(conn, now)
            row = conn.execute(
                """SELECT id FROM tasks
                   WHERE state='pending' AND (? IS NULL OR account=?)
                     AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                   ORDER BY created_at ASC, id ASC LIMIT 1""",
                (account, account, now),
            ).fetchone()
            if not row:
                conn.execute('COMMIT')
                return None
            task_id = row['id']
            conn.execute(
                """UPDATE tasks
                   SET state='running', lease_until=?, worker_id=?, attempts=attempts+1,
                       last_step='LEASED', next_attempt_at=NULL, fail_reason=NULL, updated_at=?
                   WHERE id=? AND state='pending'""",
                (now + lease_seconds, worker_id, now, task_id),
            )
            self._event(conn, task_id, 'LEASED', detail=worker_id)
            conn.execute('COMMIT')
            return self.get_task(task_id)
        finally:
            conn.close()

    def heartbeat(self, task_id: str, worker_id: str, lease_seconds: int = 60, now: int | None = None) -> bool:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            cur = conn.execute(
                """UPDATE tasks SET lease_until=?, updated_at=?
                   WHERE id=? AND state='running' AND worker_id=? AND lease_until>?""",
                (now + lease_seconds, now, task_id, worker_id, now),
            )
            return cur.rowcount == 1
        finally:
            conn.close()

    def mark_sending(self, task_id: str, worker_id: str, now: int | None = None) -> bool:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            cur = conn.execute(
                """UPDATE tasks
                   SET send_attempted=1, last_step='SENDING', wait_deadline=NULL, updated_at=?
                   WHERE id=? AND state='running' AND worker_id=? AND send_attempted=0 AND lease_until>?""",
                (now, task_id, worker_id, now),
            )
            if cur.rowcount == 1:
                self._event(conn, task_id, 'SENDING', detail='write-ahead')
            conn.execute('COMMIT')
            return cur.rowcount == 1
        finally:
            conn.close()

    def set_step(self, task_id: str, worker_id: str, step: str, now: int | None = None) -> bool:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            cur = conn.execute(
                """UPDATE tasks SET last_step=?, updated_at=?
                   WHERE id=? AND state='running' AND worker_id=?""",
                (step, now, task_id, worker_id),
            )
            if cur.rowcount == 1:
                self._event(conn, task_id, step)
            conn.execute('COMMIT')
            return cur.rowcount == 1
        finally:
            conn.close()

    def transition(
        self,
        task_id: str,
        worker_id: str,
        state: str,
        last_step: str,
        fail_reason: str | None = None,
        now: int | None = None,
        *, retry_after: float | None = None,
    ) -> bool:
        if state not in {'pending', 'verified', 'sent', 'failed', 'manual', 'cancelled'}:
            raise ValueError(f'非法状态 {state}')
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute(
                '''SELECT state, worker_id, send_attempted, callback_url, last_step,
                          wait_count, wait_deadline FROM tasks WHERE id=?''',
                (task_id,),
            ).fetchone()
            if not row or row['state'] != 'running' or row['worker_id'] != worker_id:
                conn.execute('ROLLBACK')
                return False
            next_at = deadline = None
            if retry_after is not None:
                if row['send_attempted']:
                    state, last_step, fail_reason = 'manual', 'SENDING', f'SEND_ATTEMPTED:{fail_reason}'
                else:
                    deadline = row['wait_deadline'] or now + 600
                    delay = (5, 10, 20, 30)[min(row['wait_count'], 3)]
                    delay = max(delay, math.ceil(min(600, max(0, retry_after))))
                    next_at = min(deadline, now + delay)
            if row['send_attempted'] and state in {'pending', 'failed'}:
                conn.execute('ROLLBACK')
                return False
            waiting = int(next_at is not None)
            cur = conn.execute(
                """UPDATE tasks
                   SET state=?, last_step=?, fail_reason=?, lease_until=NULL, worker_id=NULL, updated_at=?,
                       attempts=attempts-?, wait_count=wait_count+?, next_attempt_at=?, wait_deadline=?,
                       original_failure=?, failure_step=?
                   WHERE id=? AND state='running' AND worker_id=?""",
                (state, last_step, fail_reason, now, waiting, waiting, next_at, deadline,
                 fail_reason if state == 'manual' else None, row['last_step'] if state == 'manual' else None,
                 task_id, worker_id),
            )
            if cur.rowcount == 1:
                self._event(conn, task_id, state.upper(), 'warn' if state == 'manual' else 'info', fail_reason)
                if state != 'pending' and row['callback_url']:
                    self._enqueue_callback(conn, task_id, row['callback_url'], state, last_step, fail_reason, now)
            conn.execute('COMMIT')
            return cur.rowcount == 1
        finally:
            conn.close()

    def resolve_manual(self, task_id: str, resolution: str, note: str | None = None, now: int | None = None) -> Task:
        mapping = {
            'sent': ('sent', 'MANUAL_RESOLVED_SENT'),
            'not_sent': ('cancelled', 'MANUAL_NOT_SENT'),
            'cancelled': ('cancelled', 'MANUAL_CANCELLED'),
        }
        if resolution not in mapping:
            raise ValueError(f'非法 resolution：{resolution}')
        target, last_step = mapping[resolution]
        now = int(time.time()) if now is None else now
        fail_reason = note or ('MANUAL_NOT_SENT' if resolution == 'not_sent' else None)
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute('SELECT state, callback_url FROM tasks WHERE id=?', (task_id,)).fetchone()
            if not row:
                conn.execute('ROLLBACK')
                raise LookupError(task_id)
            if row['state'] != 'manual':
                conn.execute('ROLLBACK')
                raise Conflict(f'只能解决 manual 任务，当前 {row["state"]}')
            conn.execute(
                'UPDATE tasks SET state=?, last_step=?, fail_reason=?, updated_at=? WHERE id=?',
                (target, last_step, fail_reason, now, task_id),
            )
            self._event(conn, task_id, last_step, 'info', fail_reason)
            if row['callback_url']:
                self._enqueue_callback(conn, task_id, row['callback_url'], target, last_step, fail_reason, now)
            conn.execute('COMMIT')
        finally:
            conn.close()
        task = self.get_task(task_id)
        assert task is not None
        return task

    @staticmethod
    def _row_to_callback(row: sqlite3.Row) -> CallbackJob:
        return CallbackJob(
            id=row['id'],
            task_id=row['task_id'],
            url=row['url'],
            payload=row['payload'],
            state=row['state'],
            attempts=row['attempts'],
            next_at=row['next_at'],
            last_error=row['last_error'],
            created_at=row['created_at'],
            updated_at=row['updated_at'],
        )

    def list_callbacks(self, state: str | None = None, limit: int = 100) -> list[CallbackJob]:
        limit = min(max(int(limit), 1), 500)
        conn = self._conn()
        try:
            if state:
                rows = conn.execute(
                    'SELECT * FROM callback_jobs WHERE state=? ORDER BY id ASC LIMIT ?',
                    (state, limit),
                ).fetchall()
            else:
                rows = conn.execute('SELECT * FROM callback_jobs ORDER BY id ASC LIMIT ?', (limit,)).fetchall()
            return [self._row_to_callback(r) for r in rows]
        finally:
            conn.close()

    def due_callbacks(self, now: int | None = None, limit: int = 20) -> list[CallbackJob]:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            rows = conn.execute(
                """SELECT * FROM callback_jobs
                   WHERE state IN ('pending','delivering') AND next_at <= ?
                   ORDER BY id ASC LIMIT ?""",
                (now, min(max(int(limit), 1), 100)),
            ).fetchall()
            return [self._row_to_callback(r) for r in rows]
        finally:
            conn.close()

    def claim_callback(self, job_id: int, now: int | None = None) -> int | None:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            row = conn.execute(
                'SELECT state, attempts, next_at FROM callback_jobs WHERE id=?',
                (job_id,),
            ).fetchone()
            if not row or row['state'] not in ('pending', 'delivering') or row['next_at'] > now:
                conn.execute('ROLLBACK')
                return None
            attempts = row['attempts'] + 1
            conn.execute(
                """UPDATE callback_jobs
                   SET state='delivering', attempts=?, next_at=?, updated_at=?
                   WHERE id=?""",
                (attempts, now + 60, now, job_id),
            )
            conn.execute('COMMIT')
            return attempts
        finally:
            conn.close()

    def mark_callback_delivered(self, job_id: int, now: int | None = None) -> None:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE callback_jobs SET state='delivered', next_at=0, last_error=NULL, updated_at=? WHERE id=?",
                (now, job_id),
            )
        finally:
            conn.close()

    def reschedule_callback(self, job_id: int, next_at: int, last_error: str, now: int | None = None) -> None:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE callback_jobs SET state='pending', next_at=?, last_error=?, updated_at=? WHERE id=?",
                (next_at, last_error[:300], now, job_id),
            )
        finally:
            conn.close()

    def mark_callback_dead(self, job_id: int, last_error: str, now: int | None = None) -> None:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute(
                "UPDATE callback_jobs SET state='dead', next_at=0, last_error=?, updated_at=? WHERE id=?",
                (last_error[:300], now, job_id),
            )
        finally:
            conn.close()

    def expire_leases(self, now: int | None = None) -> int:
        now = int(time.time()) if now is None else now
        conn = self._conn()
        try:
            conn.execute('BEGIN IMMEDIATE')
            rows = conn.execute(
                """SELECT id, attempts, send_attempted, callback_url FROM tasks
                   WHERE state='running' AND lease_until IS NOT NULL AND lease_until <= ?""",
                (now,),
            ).fetchall()
            count = 0
            for row in rows:
                if row['send_attempted']:
                    state, step, reason = 'manual', 'SENDING', 'LEASE_EXPIRED_AFTER_SENDING'
                elif row['attempts'] >= self.max_attempts:
                    state, step, reason = 'manual', 'LEASE_EXPIRED', 'LEASE_EXPIRED_MAX_ATTEMPTS'
                else:
                    state, step, reason = 'pending', 'LEASE_EXPIRED', None
                conn.execute(
                    """UPDATE tasks SET state=?, last_step=?, fail_reason=?, lease_until=NULL,
                       worker_id=NULL, updated_at=?, original_failure=?,
                       failure_step=CASE WHEN ?='manual' THEN last_step END,
                       wait_deadline=CASE WHEN ?='pending' THEN wait_deadline END WHERE id=?""",
                    (state, step, reason, now, reason, state, state, row['id']),
                )
                self._event(conn, row['id'], state.upper(), 'warn' if state == 'manual' else 'info', reason)
                if state == 'manual' and row['callback_url']:
                    self._enqueue_callback(conn, row['id'], row['callback_url'], 'manual', step, reason, now)
                count += 1
            conn.execute('COMMIT')
            return count
        finally:
            conn.close()

    def events(self, task_id: str, limit: int = 200) -> list[dict[str, Any]]:
        conn = self._conn()
        try:
            rows = conn.execute(
                'SELECT id, step, level, detail, created_at FROM task_events WHERE task_id=? ORDER BY id ASC LIMIT ?',
                (task_id, min(max(limit, 1), 500)),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def stats(self) -> dict[str, int]:
        conn = self._conn()
        try:
            rows = conn.execute('SELECT state, COUNT(*) AS n FROM tasks GROUP BY state').fetchall()
            return {r['state']: r['n'] for r in rows}
        finally:
            conn.close()
