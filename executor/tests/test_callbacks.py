from __future__ import annotations

import hashlib
import hmac
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.callback import CallbackDispatcher
from app.schemas import TaskCreate
from app.store import Conflict, TaskStore

INST = '6072695e63'
AUTH = {'Authorization': 'Bearer test-token'}


def make_task(store: TaskStore, key: str = 'k1', callback: str | None = 'http://crm.test/hook'):
    return store.create_task(
        TaskCreate(
            account=INST,
            contact='农夫三拳',
            kind='text',
            payload={'text': '你好'},
            idempotencyKey=key,
            callbackUrl=callback,
        )
    )


def sent_job(store: TaskStore):
    task = make_task(store)
    assert store.lease_next('w1', now=1000) is not None
    assert store.transition(task.id, 'w1', 'sent', 'SENT', now=1001) is True
    jobs = store.list_callbacks()
    assert len(jobs) == 1
    return task, jobs[0]


def test_transition_enqueues_callback(store):
    task, job = sent_job(store)
    assert job.task_id == task.id
    assert job.state == 'pending'
    payload = json.loads(job.payload)
    assert payload['taskId'] == task.id
    assert payload['state'] == 'sent'
    assert payload['eventsUrl'] == f'/tasks/{task.id}'


def test_dispatcher_hmac_retry_then_delivered(store):
    _, job = sent_job(store)
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(500, text='boom')
        return httpx.Response(200, text='ok')

    client = httpx.Client(transport=httpx.MockTransport(handler))
    dispatcher = CallbackDispatcher(store, 'secret', schedule=(10,), client=client)
    first = dispatcher.deliver_due(now=1001)
    assert first['failed'] == 1
    assert store.list_callbacks('pending')[0].next_at == 1011

    second = dispatcher.deliver_due(now=1011)
    assert second['delivered'] == 1
    assert store.list_callbacks('delivered')[0].id == job.id

    signature = hmac.new(b'secret', calls[-1].content, hashlib.sha256).hexdigest()
    assert calls[-1].headers['x-woc-signature'] == f'sha256={signature}'
    assert calls[-1].headers['x-woc-task-id'] == job.task_id


def test_dispatcher_dead_letter(store):
    _, job = sent_job(store)
    calls = {'n': 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls['n'] += 1
        return httpx.Response(500, text='boom')

    dispatcher = CallbackDispatcher(
        store,
        'secret',
        schedule=(1,),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert dispatcher.deliver_due(now=1001)['failed'] == 1
    assert dispatcher.deliver_due(now=1002)['dead'] == 1
    dead = store.list_callbacks('dead')
    assert len(dead) == 1 and dead[0].id == job.id
    assert dead[0].attempts == 2
    assert calls['n'] == 2


def test_resolve_manual_enqueues_callback(store):
    task = make_task(store)
    store.lease_next('w1', now=1000)
    store.mark_sending(task.id, 'w1', now=1001)
    assert store.transition(task.id, 'w1', 'manual', 'SENDING', 'SEND_RESULT_UNCERTAIN', now=1002) is True

    resolved = store.resolve_manual(task.id, 'sent', 'human confirmed')
    assert resolved.state == 'sent'
    assert resolved.last_step == 'MANUAL_RESOLVED_SENT'
    jobs = store.list_callbacks()
    assert len(jobs) == 2  # transition manual + resolve sent
    payloads = [json.loads(j.payload) for j in jobs]
    assert any(p['state'] == 'sent' for p in payloads)
    with pytest.raises(Conflict):
        store.resolve_manual(task.id, 'cancelled')


def test_resolve_api(client: TestClient):
    store = client.app.state.store
    task = make_task(store)
    store.lease_next('w1', now=1000)
    store.mark_sending(task.id, 'w1', now=1001)
    store.transition(task.id, 'w1', 'manual', 'SENDING', 'SEND_RESULT_UNCERTAIN', now=1002)

    r = client.post(f'/tasks/{task.id}/resolve', json={'resolution': 'sent', 'note': 'ok'}, headers=AUTH)
    assert r.status_code == 200
    assert r.json()['state'] == 'sent'
    assert client.post(f'/tasks/{task.id}/resolve', json={'resolution': 'sent'}, headers=AUTH).status_code == 409

    callbacks = client.get('/callbacks?state=pending', headers=AUTH)
    assert callbacks.status_code == 200
    assert len(callbacks.json()['callbacks']) >= 1
