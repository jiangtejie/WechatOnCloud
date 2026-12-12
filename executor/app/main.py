from __future__ import annotations

import logging
import threading

import uvicorn

from .api import create_app
from .config import load_config

log = logging.getLogger('woc.executor')

app = create_app(load_config())


def _start_worker() -> None:
    cfg = app.state.config
    if not cfg.worker_enabled:
        return
    if not cfg.agent_token or not cfg.instance_id:
        log.warning('WOC_WORKER_ENABLED=1 但缺少 WOC_AGENT_TOKEN / WOC_AGENT_INSTANCE，worker 未启动')
        return
    from .ocr import RapidOcrEngine
    from .panel import PanelClient, parse_resolution
    from .runner import Runner, RunnerConfig

    panel = PanelClient(cfg.panel_url, cfg.agent_token, cfg.instance_id, cfg.request_timeout)
    ocr = RapidOcrEngine()
    runner = Runner(
        app.state.store,
        panel,
        ocr,
        cfg.worker_id,
        RunnerConfig(resolution=parse_resolution(cfg.resolution), poll_seconds=cfg.poll_seconds),
    )
    threading.Thread(target=runner.run_forever, name='woc-worker', daemon=True).start()
    log.info('executor worker 已启动：instance=%s resolution=%s', cfg.instance_id, cfg.resolution)


def _start_callbacks() -> None:
    cfg = app.state.config
    if not cfg.callback_secret:
        log.info('未配置 WOC_CALLBACK_SECRET：回调只入队、不投递')
        return
    from .callback import CallbackDispatcher

    dispatcher = CallbackDispatcher(app.state.store, cfg.callback_secret, poll_seconds=cfg.callback_poll_seconds)
    threading.Thread(target=dispatcher.run_forever, name='woc-callbacks', daemon=True).start()
    log.info('callback dispatcher 已启动')


_start_worker()
_start_callbacks()

if __name__ == '__main__':
    uvicorn.run('app.main:app', host='0.0.0.0', port=8090)
