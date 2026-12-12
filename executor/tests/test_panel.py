from __future__ import annotations

import httpx
import pytest

from app.panel import (
    HumanViewerActive,
    InstanceNotRunning,
    PanelClient,
    PanelError,
    PreflightError,
    parse_resolution,
)

INST = '6072695e63'


def make_client(handler) -> PanelClient:
    return PanelClient('http://panel.test', 'token', INST, transport=httpx.MockTransport(handler))


def test_ensure_no_viewer():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={'viewers': 1, 'display': {'width': 1430, 'height': 784}})

    client = make_client(handler)
    with pytest.raises(HumanViewerActive):
        client.ensure_no_viewer()

    def free(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={'viewers': 0, 'display': {'width': 1430, 'height': 784}})

    assert make_client(free).ensure_no_viewer()['viewers'] == 0


def test_screen_etag_and_304():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params['format'] == 'png'
        assert request.url.params['region'] == 'full'
        if request.headers.get('if-none-match') == '"abc"':
            return httpx.Response(304)
        return httpx.Response(
            200,
            content=b'\x89PNG\r\n\x1a\nxxxx',
            headers={'x-woc-display': '1360x768', 'etag': '"abc"'},
        )

    client = make_client(handler)
    frame = client.screen()
    assert frame is not None and frame.png.startswith(b'\x89PNG') and frame.width == 1360
    assert frame.etag == '"abc"'
    assert client.screen(etag=frame.etag) is None


def test_pin_and_preflight():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path.endswith('/health'):
            return httpx.Response(200, json={'viewers': 0, 'display': {'width': 1430, 'height': 784}})
        if request.url.path.endswith('/resolution'):
            import json

            assert json.loads(request.content) == {'width': 1360, 'height': 768}
            return httpx.Response(200, json={'ok': True, 'width': 1360, 'height': 768, 'windowId': '1'})
        if request.url.path.endswith('/window'):
            return httpx.Response(200, json={'display': {'width': 1360, 'height': 768}, 'activeWindow': {'title': '微信'}})
        raise AssertionError(request.url.path)

    client = make_client(handler)
    pre = client.preflight()
    assert pre.display == (1360, 768)
    assert pre.window_title == '微信'
    assert calls == [
        f'/api/agent/instances/{INST}/health',
        f'/api/agent/instances/{INST}/resolution',
        f'/api/agent/instances/{INST}/window',
    ]


def test_preflight_rejects_modal_window():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith('/health'):
            return httpx.Response(200, json={'viewers': 0})
        if request.url.path.endswith('/resolution'):
            return httpx.Response(200, json={'ok': True, 'width': 1360, 'height': 768})
        return httpx.Response(200, json={'activeWindow': {'title': '退出登录'}})

    with pytest.raises(PreflightError):
        make_client(handler).preflight()


def test_post_actions_are_not_retried():
    calls = {'n': 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls['n'] += 1
        return httpx.Response(500, text='boom')

    with pytest.raises(PanelError):
        make_client(handler).click(0.5, 0.5)
    assert calls['n'] == 1


def test_423_maps_to_human_viewer():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(423, json={'error': 'human_active'})

    with pytest.raises(HumanViewerActive):
        make_client(handler).click(0.5, 0.5)


def test_409_maps_to_not_running():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={'error': '实例未运行'})

    with pytest.raises(InstanceNotRunning):
        make_client(handler).ensure_no_viewer()


def test_parse_resolution():
    assert parse_resolution('1360x768') == (1360, 768)
    with pytest.raises(ValueError):
        parse_resolution('bad')
