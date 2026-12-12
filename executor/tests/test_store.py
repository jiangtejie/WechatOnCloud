from __future__ import annotations

import threading

import pytest

from app.store import Conflict, DuplicateTask, TaskStore


def test_create_get_and_duplicate(store: TaskStore, make_req):
    task = store.create_task(make_req())
    assert task.state == 'pending'
    assert task.attempts == 0
    assert store.get_task(task.id).id == task.id

    with pytest.raises(DuplicateTask) as ei:
        store.create_task(make_req())
    assert ei.value.task_id == task.id


def test_cancel_only_pending(store: TaskStore, make_req):
    task = store.create_task(make_req())
    cancelled = store.cancel_task(task.id)
    assert cancelled.state == 'cancelled'
    with pytest.raises(Conflict):
        store.cancel_task(task.id)

    other = store.create_task(make_req(idempotencyKey='k2'))
    store.lease_next('w1')
    with pytest.raises(Conflict):
        store.cancel_task(other.id)


def test_lease_is_atomic_across_connections(tmp_path, make_req):
    s1 = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    s1.init()
    s1.create_task(make_req())
    s2 = TaskStore(tmp_path / 'tasks.db', max_attempts=3)

    results: list[object] = []
    barrier = threading.Barrier(2)

    def worker(store: TaskStore, worker_id: str):
        barrier.wait()
        results.append(store.lease_next(worker_id, now=1000))

    t1 = threading.Thread(target=worker, args=(s1, 'w1'))
    t2 = threading.Thread(target=worker, args=(s2, 'w2'))
    t1.start(); t2.start(); t1.join(); t2.join()

    leased = [r for r in results if r is not None]
    assert len(leased) == 1
    assert leased[0].state == 'running'
    assert leased[0].attempts == 1
    assert s1.lease_next('w1', now=1001) is None


def test_heartbeat_requires_owner(store: TaskStore, make_req):
    task = store.create_task(make_req())
    leased = store.lease_next('w1', lease_seconds=60, now=1000)
    assert leased is not None
    assert store.heartbeat(task.id, 'w1', now=1010) is True
    assert store.heartbeat(task.id, 'w2', now=1010) is False
    row = store.get_task(task.id)
    assert row.lease_until == 1070


def test_mark_sending_and_no_retry_after_send(store: TaskStore, make_req):
    task = store.create_task(make_req())
    leased = store.lease_next('w1', now=1000)
    assert leased is not None
    assert store.mark_sending(task.id, 'w1', now=1001) is True
    assert store.get_task(task.id).send_attempted is True
    assert store.mark_sending(task.id, 'w2', now=1002) is False
    assert store.transition(task.id, 'w1', 'failed', 'FAILED', 'X', now=1003) is False
    assert store.transition(task.id, 'w1', 'sent', 'SENT', now=1003) is True
    row = store.get_task(task.id)
    assert row.state == 'sent'
    assert row.worker_id is None


def test_expire_leases_requeue_or_manual(store: TaskStore, make_req, tmp_path):
    first = store.create_task(make_req(idempotencyKey='a'))
    store.lease_next('w1', lease_seconds=60, now=1000)
    assert store.expire_leases(now=1030) == 0
    assert store.expire_leases(now=1100) == 1
    assert store.get_task(first.id).state == 'pending'
    assert store.get_task(first.id).attempts == 1

    again = store.lease_next('w1', lease_seconds=60, now=1200)
    assert again is not None and again.id == first.id
    assert store.mark_sending(first.id, 'w1', now=1201) is True
    assert store.expire_leases(now=1300) == 1
    row = store.get_task(first.id)
    assert row.state == 'manual'
    assert row.fail_reason == 'LEASE_EXPIRED_AFTER_SENDING'
    assert row.send_attempted is True


def test_lease_by_account(store: TaskStore, make_req):
    a = store.create_task(make_req(idempotencyKey='acc-a'))
    b = store.create_task(make_req(idempotencyKey='acc-b', account='0123456789'))
    leased = store.lease_next('w1', now=1000, account='6072695e63')
    assert leased is not None and leased.id == a.id
    assert store.lease_next('w1', now=1001, account='6072695e63') is None
    other = store.lease_next('w2', now=1001, account='0123456789')
    assert other is not None and other.id == b.id
