from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.api import create_app
from app.config import Config
from app.schemas import TaskCreate
from app.store import TaskStore


@pytest.fixture
def store(tmp_path) -> TaskStore:
    s = TaskStore(tmp_path / 'tasks.db', max_attempts=3)
    s.init()
    return s


@pytest.fixture
def client(tmp_path) -> TestClient:
    cfg = Config(db_path=tmp_path / 'tasks.db', api_token='test-token', max_attempts=3)
    return TestClient(create_app(cfg))


@pytest.fixture
def make_req():
    def _make(**overrides) -> TaskCreate:
        data = dict(
            account='6072695e63',
            contact='农夫三拳',
            kind='text',
            payload={'text': '你好'},
            idempotencyKey='k1',
        )
        data.update(overrides)
        return TaskCreate(**data)

    return _make
