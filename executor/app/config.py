from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    db_path: Path
    api_token: str
    worker_id: str = 'worker-1'
    lease_seconds: int = 60
    heartbeat_seconds: int = 15
    max_attempts: int = 3
    panel_url: str = 'http://127.0.0.1:36080'
    agent_token: str = ''
    instance_id: str = ''
    instances: tuple[str, ...] = ()
    resolution: str = '1360x768'
    request_timeout: float = 15.0
    worker_enabled: bool = False
    poll_seconds: float = 2.0
    callback_secret: str = ''
    callback_poll_seconds: float = 5.0


def _positive_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


def _positive_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


def _instance_ids(env) -> tuple[str, ...]:
    raw = (env.get('WOC_EXECUTOR_INSTANCES') or '').strip()
    if raw:
        return tuple(s.strip() for s in raw.split(',') if re.fullmatch(r'[0-9a-f]{10}', s.strip()))
    single = (env.get('WOC_AGENT_INSTANCE') or '').strip()
    return (single,) if re.fullmatch(r'[0-9a-f]{10}', single) else ()


def load_config() -> Config:
    db_path = Path(os.getenv('WOC_EXECUTOR_DB', 'data/executor/tasks.db')).expanduser()
    ids = _instance_ids(os.environ)
    return Config(
        db_path=db_path.resolve(),
        api_token=os.getenv('WOC_EXECUTOR_TOKEN', '').strip(),
        worker_id=os.getenv('WOC_WORKER_ID', 'worker-1').strip() or 'worker-1',
        lease_seconds=_positive_int('WOC_LEASE_SECONDS', 60),
        heartbeat_seconds=_positive_int('WOC_HEARTBEAT_SECONDS', 15),
        max_attempts=_positive_int('WOC_MAX_ATTEMPTS', 3),
        panel_url=os.getenv('WOC_PANEL_URL', 'http://127.0.0.1:36080').strip() or 'http://127.0.0.1:36080',
        agent_token=os.getenv('WOC_AGENT_TOKEN', '').strip(),
        instance_id=ids[0] if ids else '',
        instances=ids,
        resolution=os.getenv('WOC_AGENT_RESOLUTION', '1360x768').strip() or '1360x768',
        request_timeout=_positive_float('WOC_REQUEST_TIMEOUT', 15.0),
        worker_enabled=os.getenv('WOC_WORKER_ENABLED', '0') == '1',
        poll_seconds=_positive_float('WOC_POLL_SECONDS', 2.0),
        callback_secret=os.getenv('WOC_CALLBACK_SECRET', '').strip(),
        callback_poll_seconds=_positive_float('WOC_CALLBACK_POLL_SECONDS', 5.0),
    )
