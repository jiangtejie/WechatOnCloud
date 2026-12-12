from __future__ import annotations

import base64

from fastapi.testclient import TestClient

AUTH = {'Authorization': 'Bearer test-token'}


def test_auth_and_health(client: TestClient):
    assert client.get('/health').status_code == 200
    assert client.get('/tasks').status_code == 401
    assert client.get('/tasks', headers={'Authorization': 'Bearer wrong'}).status_code == 401


def test_create_get_list_cancel(client: TestClient):
    body = {
        'account': '6072695e63',
        'contact': '农夫三拳',
        'kind': 'text',
        'payload': {'text': '你好'},
        'idempotencyKey': 'biz-1',
    }
    r = client.post('/tasks', json=body, headers=AUTH)
    assert r.status_code == 202
    task_id = r.json()['taskId']
    assert r.json()['state'] == 'pending'

    dup = client.post('/tasks', json=body, headers=AUTH)
    assert dup.status_code == 409
    assert dup.json()['taskId'] == task_id

    got = client.get(f'/tasks/{task_id}', headers=AUTH)
    assert got.status_code == 200
    assert got.json()['idempotencyKey'] == 'biz-1'
    assert got.json()['sendAttempted'] is False

    listed = client.get('/tasks?state=pending', headers=AUTH)
    assert listed.status_code == 200
    assert [t['taskId'] for t in listed.json()['tasks']] == [task_id]

    cancelled = client.post(f'/tasks/{task_id}/cancel', headers=AUTH)
    assert cancelled.status_code == 200
    assert cancelled.json()['state'] == 'cancelled'
    assert client.post(f'/tasks/{task_id}/cancel', headers=AUTH).status_code == 409


def test_invalid_payloads(client: TestClient):
    base = {
        'account': '6072695e63',
        'contact': '农夫三拳',
        'kind': 'text',
        'payload': {'text': '你好'},
        'idempotencyKey': 'x',
    }
    assert client.post('/tasks', json={**base, 'account': 'bad'}, headers=AUTH).status_code == 422
    assert client.post('/tasks', json={**base, 'payload': {'text': ''}}, headers=AUTH).status_code == 422

    big = base64.b64encode(b'x' * 1_000_001).decode()
    image = {
        **base,
        'kind': 'image',
        'idempotencyKey': 'img',
        'payload': {'mime': 'image/png', 'base64': big},
    }
    assert client.post('/tasks', json=image, headers=AUTH).status_code == 422
