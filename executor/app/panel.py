from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

import httpx


class PanelError(Exception):
    def __init__(self, status: int, message: str, code: str = ''):
        super().__init__(message)
        self.status = status
        self.code = code


class HumanViewerActive(PanelError):
    def __init__(self, viewers: int):
        super().__init__(423, f'有 {viewers} 个 viewer 正在看桌面，自动化暂停', 'human_active')


class InstanceNotRunning(PanelError):
    def __init__(self, message: str):
        super().__init__(409, message, 'not_running')


class RateLimited(PanelError):
    def __init__(self, retry_after: float):
        super().__init__(429, 'agent 接口被限流', 'rate_limited')
        self.retry_after = retry_after


class PreflightError(Exception):
    pass


@dataclass
class ScreenFrame:
    png: bytes
    width: int
    height: int
    etag: str | None


@dataclass
class Preflight:
    display: tuple[int, int]
    window_title: str


def parse_resolution(value: str) -> tuple[int, int]:
    match = re.fullmatch(r'(\d{3,4})x(\d{3,4})', value.strip().lower())
    if not match:
        raise ValueError(f'分辨率格式不正确：{value}')
    width, height = int(match.group(1)), int(match.group(2))
    if width < 640 or height < 480:
        raise ValueError('分辨率过小')
    return width, height


class PanelClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        instance_id: str,
        timeout: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ):
        if not token:
            raise ValueError('缺少 WOC_AGENT_TOKEN')
        if not instance_id:
            raise ValueError('缺少 WOC_AGENT_INSTANCE')
        self.base_url = base_url.rstrip('/')
        self.instance_id = instance_id
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={'Authorization': f'Bearer {token}'},
            timeout=timeout,
            transport=transport,
        )

    def close(self) -> None:
        self._client.close()

    def _path(self, suffix: str) -> str:
        return f'/api/agent/instances/{self.instance_id}{suffix}'

    def _request(self, method: str, suffix: str, *, retry_get: bool = False, **kwargs: Any) -> httpx.Response:
        attempts = 2 if retry_get and method == 'GET' else 1
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                response = self._client.request(method, self._path(suffix), **kwargs)
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    time.sleep(0.3 * (attempt + 1))
                    continue
                raise PanelError(0, f'面板不可达：{exc}') from exc
            if response.status_code == 304:
                return response
            if 200 <= response.status_code < 300:
                return response
            if response.status_code >= 500 and attempt + 1 < attempts:
                last_exc = PanelError(response.status_code, response.text[:300])
                time.sleep(0.3 * (attempt + 1))
                continue
            self._raise_for(response)
        raise PanelError(0, f'面板请求失败：{last_exc}')

    @staticmethod
    def _raise_for(response: httpx.Response) -> None:
        status = response.status_code
        body = response.text[:300]
        if status == 423:
            raise HumanViewerActive(1)
        if status == 409:
            raise InstanceNotRunning(body or '实例未运行')
        if status == 429:
            try:
                retry_after = float(response.headers.get('retry-after', '1'))
            except ValueError:
                retry_after = 1.0
            raise RateLimited(retry_after)
        if status in (401, 403):
            raise PanelError(status, f'面板拒绝：{body}', 'unauthorized')
        raise PanelError(status, body or f'HTTP {status}')

    def health(self) -> dict[str, Any]:
        return self._request('GET', '/health', retry_get=True).json()

    def capabilities(self) -> dict[str, Any]:
        return self._request('GET', '/capabilities', retry_get=True).json()

    def window(self) -> dict[str, Any]:
        return self._request('GET', '/window', retry_get=True).json()

    def screen(self, *, format: str = 'png', region: str = 'full', etag: str | None = None) -> ScreenFrame | None:
        headers = {'If-None-Match': etag} if etag else None
        response = self._request(
            'GET',
            '/screen',
            retry_get=True,
            params={'format': format, 'region': region},
            headers=headers,
        )
        if response.status_code == 304:
            return None
        display = response.headers.get('x-woc-display', '')
        match = re.fullmatch(r'(\d+)x(\d+)', display)
        width = int(match.group(1)) if match else 0
        height = int(match.group(2)) if match else 0
        return ScreenFrame(response.content, width, height, response.headers.get('etag'))

    def ensure_no_viewer(self) -> dict[str, Any]:
        health = self.health()
        viewers = int(health.get('viewers', 0) or 0)
        if viewers > 0:
            raise HumanViewerActive(viewers)
        return health

    def pin_resolution(self, width: int = 1360, height: int = 768) -> dict[str, Any]:
        return self._request('POST', '/resolution', json={'width': width, 'height': height}).json()

    def preflight(self, width: int = 1360, height: int = 768) -> Preflight:
        self.ensure_no_viewer()
        pinned = self.pin_resolution(width, height)
        pinned_w = int(pinned.get('width', 0) or 0)
        pinned_h = int(pinned.get('height', 0) or 0)
        if (pinned_w, pinned_h) != (width, height):
            raise PreflightError(f'分辨率未生效：期望 {width}x{height}，实际 {pinned_w}x{pinned_h}')
        window = self.window()
        active = window.get('activeWindow') or {}
        title = str(active.get('title') or '')
        if title != '微信':
            raise PreflightError(f'前台窗口不是微信：{title or "无"}')
        return Preflight(display=(pinned_w, pinned_h), window_title=title)

    def click(self, x: float, y: float, button: str = 'left') -> dict[str, Any]:
        return self._request('POST', '/pointer', json={'action': 'click', 'x': x, 'y': y, 'button': button}).json()

    def wheel(self, x: float, y: float, delta_y: int) -> dict[str, Any]:
        return self._request('POST', '/pointer', json={'action': 'wheel', 'x': x, 'y': y, 'deltaY': delta_y}).json()

    def type_text(self, text: str) -> dict[str, Any]:
        return self._request('POST', '/type', json={'text': text}).json()

    def paste_text(self, text: str) -> dict[str, Any]:
        return self._request('POST', '/paste-text', json={'text': text}).json()

    def paste_image(self, base64_data: str, mime: str) -> dict[str, Any]:
        return self._request('POST', '/paste-image', json={'base64': base64_data, 'mime': mime}).json()

    def key(self, key: str) -> dict[str, Any]:
        return self._request('POST', '/key', json={'key': key}).json()
