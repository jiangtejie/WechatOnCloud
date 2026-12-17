from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Config, load_config
from .schemas import ResolveRequest, TaskCreate
from .store import Conflict, DuplicateTask, Task, TaskStore


UI_DIR = Path(__file__).parent / 'static'
UI_FILE = UI_DIR / 'index.html'


def _serialize(task: Task, include_payload: bool = True) -> dict[str, Any]:
    data: dict[str, Any] = {
        'taskId': task.id,
        'idempotencyKey': task.idempotency_key,
        'account': task.account,
        'contact': task.contact,
        'contactNorm': task.contact_norm,
        'kind': task.kind,
        'state': task.state,
        'dryRun': task.dry_run,
        'attempts': task.attempts,
        'waitCount': task.wait_count,
        'nextAttemptAt': task.next_attempt_at,
        'waitDeadline': task.wait_deadline,
        'originalFailure': task.original_failure,
        'failureStep': task.failure_step,
        'leaseUntil': task.lease_until,
        'workerId': task.worker_id,
        'lastStep': task.last_step,
        'failReason': task.fail_reason,
        'sendAttempted': task.send_attempted,
        'callbackUrl': task.callback_url,
        'createdAt': task.created_at,
        'updatedAt': task.updated_at,
    }
    if include_payload:
        data['payload'] = task.payload
    return data


def _configured_instances(cfg: Config) -> list[dict[str, str]]:
    labels = {i: {'id': i, 'label': i} for i in cfg.instances}
    if labels and cfg.agent_token:
        try:
            response = httpx.get(
                f"{cfg.panel_url.rstrip('/')}/api/agent/instances",
                headers={'Authorization': f'Bearer {cfg.agent_token}'},
                timeout=2.0,
            )
            if response.status_code == 200:
                for item in response.json().get('instances', []):
                    if item.get('id') in labels:
                        labels[item['id']]['label'] = item.get('name') or item['id']
        except Exception:
            pass
    return list(labels.values())


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or load_config()
    store = TaskStore(cfg.db_path, cfg.max_attempts)
    store.init()
    app = FastAPI(title='woc-executor', version='0.1.0')
    app.state.store = store
    app.state.config = cfg

    @app.middleware('http')
    async def no_cache_ui(request: Request, call_next):
        response = await call_next(request)
        if request.url.path in {'/', '/ui'} or request.url.path.startswith('/static/'):
            response.headers['Cache-Control'] = 'no-cache'
        return response

    def auth(authorization: str | None = Header(default=None)) -> None:
        if not cfg.api_token:
            raise HTTPException(status_code=503, detail='WOC_EXECUTOR_TOKEN 未配置')
        expected = f'Bearer {cfg.api_token}'
        if not authorization or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail='unauthorized')

    app.mount('/static', StaticFiles(directory=UI_DIR), name='static')

    @app.get('/', include_in_schema=False)
    @app.get('/ui', include_in_schema=False)
    def ui() -> FileResponse:
        return FileResponse(UI_FILE)

    @app.get('/health')
    def health() -> dict[str, Any]:
        return {'ok': True, 'workerId': cfg.worker_id, 'queue': store.stats()}

    @app.get('/config', dependencies=[Depends(auth)])
    def executor_config() -> dict[str, Any]:
        return {
            'instanceId': cfg.instance_id,
            'instances': _configured_instances(cfg),
            'workerEnabled': cfg.worker_enabled,
            'resolution': cfg.resolution,
        }

    @app.post('/tasks', status_code=202, dependencies=[Depends(auth)])
    def create_task(req: TaskCreate) -> Any:
        try:
            task = store.create_task(req)
        except DuplicateTask as exc:
            return JSONResponse(
                status_code=409,
                content={'error': 'DUPLICATE_IDEMPOTENCY_KEY', 'taskId': exc.task_id},
            )
        return {'taskId': task.id, 'state': task.state}

    @app.get('/tasks', dependencies=[Depends(auth)])
    def list_tasks(
        state: str | None = Query(default=None),
        account: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
        order: Literal['asc', 'desc'] = Query(default='asc'),
    ) -> dict[str, Any]:
        allowed = {'pending', 'running', 'verified', 'sent', 'failed', 'manual', 'cancelled'}
        if state and state not in allowed:
            raise HTTPException(status_code=400, detail='非法 state')
        return {
            'tasks': [
                _serialize(t, include_payload=False)
                for t in store.list_tasks(state=state, account=account, limit=limit, order=order)
            ]
        }

    @app.get('/tasks/{task_id}', dependencies=[Depends(auth)])
    def get_task(task_id: str) -> dict[str, Any]:
        task = store.get_task(task_id)
        if not task:
            raise HTTPException(status_code=404, detail='任务不存在')
        return _serialize(task)

    @app.get('/tasks/{task_id}/events', dependencies=[Depends(auth)])
    def task_events(task_id: str) -> dict[str, Any]:
        if not store.get_task(task_id):
            raise HTTPException(status_code=404, detail='任务不存在')
        return {'events': store.events(task_id)}

    @app.post('/tasks/{task_id}/cancel', dependencies=[Depends(auth)])
    def cancel_task(task_id: str) -> dict[str, Any]:
        try:
            task = store.cancel_task(task_id)
        except LookupError:
            raise HTTPException(status_code=404, detail='任务不存在') from None
        except Conflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return _serialize(task)

    @app.post('/tasks/{task_id}/resolve', dependencies=[Depends(auth)])
    def resolve_task(task_id: str, body: ResolveRequest) -> dict[str, Any]:
        try:
            task = store.resolve_manual(task_id, body.resolution, body.note)
        except LookupError:
            raise HTTPException(status_code=404, detail='任务不存在') from None
        except Conflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return _serialize(task)

    @app.get('/callbacks', dependencies=[Depends(auth)])
    def list_callbacks(
        state: str | None = Query(default=None),
        limit: int = Query(default=50, ge=1, le=200),
    ) -> dict[str, Any]:
        allowed = {'pending', 'delivering', 'delivered', 'dead'}
        if state and state not in allowed:
            raise HTTPException(status_code=400, detail='非法 state')
        jobs = store.list_callbacks(state=state, limit=limit)
        return {
            'callbacks': [
                {
                    'id': j.id,
                    'taskId': j.task_id,
                    'url': j.url,
                    'state': j.state,
                    'attempts': j.attempts,
                    'nextAt': j.next_at,
                    'lastError': j.last_error,
                    'createdAt': j.created_at,
                    'updatedAt': j.updated_at,
                }
                for j in jobs
            ]
        }

    return app
