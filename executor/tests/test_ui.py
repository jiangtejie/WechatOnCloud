from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Config

AUTH = {'Authorization': 'Bearer test-token'}


def create_task(client: TestClient, key: str = 'ui-1') -> str:
    r = client.post(
        '/tasks',
        json={
            'account': '6072695e63',
            'contact': '文件传输助手',
            'kind': 'text',
            'payload': {'text': '任务页测试'},
            'idempotencyKey': key,
        },
        headers=AUTH,
    )
    assert r.status_code == 202
    return r.json()['taskId']


def test_ui_page(client: TestClient):
    r = client.get('/')
    assert r.status_code == 200
    assert 'text/html' in r.headers.get('content-type', '')
    assert '任务' in r.text
    assert '新建发送任务' in r.text
    assert 'WOC_EXECUTOR_TOKEN' in r.text


def test_ui_static_assets(client: TestClient):
    assert client.get('/').headers.get('cache-control') == 'no-cache'
    for path in (
        '/static/app.css',
        '/static/components.css',
        '/static/ui.js',
        '/static/render.js',
        '/static/app.js',
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.headers.get('cache-control') == 'no-cache', path


def test_list_omits_payload_and_events_api(client: TestClient):
    task_id = create_task(client)
    listed = client.get('/tasks', headers=AUTH)
    assert listed.status_code == 200
    assert 'payload' not in listed.json()['tasks'][0]

    events = client.get(f'/tasks/{task_id}/events', headers=AUTH)
    assert events.status_code == 200
    rows = events.json()['events']
    assert any(e['step'] == 'CREATED' for e in rows)

    assert client.get(f'/tasks/{task_id}/events').status_code == 401
    assert client.get('/tasks/does-not-exist/events', headers=AUTH).status_code == 404


def test_config_api(client: TestClient):
    assert client.get('/config').status_code == 401
    r = client.get('/config', headers=AUTH)
    assert r.status_code == 200
    data = r.json()
    assert 'instanceId' in data
    assert isinstance(data['instances'], list)
    assert 'workerEnabled' in data
    assert 'resolution' in data


def test_config_lists_multiple_instances(tmp_path):
    cfg = Config(
        db_path=tmp_path / 'tasks.db',
        api_token='test-token',
        instances=('6072695e63', '0123456789'),
        instance_id='6072695e63',
    )
    client = TestClient(create_app(cfg))
    data = client.get('/config', headers=AUTH).json()
    ids = [item['id'] for item in data['instances']]
    assert ids == ['6072695e63', '0123456789']
