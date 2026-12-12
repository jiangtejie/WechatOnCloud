from __future__ import annotations

import base64
import binascii
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ACCOUNT_RE = re.compile(r'^[0-9a-f]{10}$')
IMAGE_MIMES = {'image/png', 'image/jpeg'}
MAX_IMAGE_BYTES = 1_000_000


def normalize_contact(value: str) -> str:
    text = unicodedata.normalize('NFKC', value).strip()
    return re.sub(r'\s+', '', text)


class TaskCreate(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    account: str
    contact: str = Field(min_length=1, max_length=64)
    kind: Literal['text', 'image']
    payload: dict[str, Any]
    idempotency_key: str = Field(alias='idempotencyKey', min_length=1, max_length=128)
    dry_run: bool = Field(default=False, alias='dryRun')
    callback_url: str | None = Field(default=None, alias='callbackUrl')

    @field_validator('account')
    @classmethod
    def _account(cls, value: str) -> str:
        if not ACCOUNT_RE.fullmatch(value):
            raise ValueError('account 必须是 10 位十六进制实例 id')
        return value

    @field_validator('callback_url')
    @classmethod
    def _callback(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not value.startswith(('http://', 'https://')):
            raise ValueError('callbackUrl 必须是 http(s)')
        return value

    @model_validator(mode='after')
    def _payload(self) -> 'TaskCreate':
        if self.kind == 'text':
            text = self.payload.get('text')
            if not isinstance(text, str) or not (1 <= len(text) <= 8000):
                raise ValueError('text payload 需要 1..8000 字符的 text')
            return self
        b64 = self.payload.get('base64')
        mime = self.payload.get('mime')
        if not isinstance(mime, str) or mime not in IMAGE_MIMES:
            raise ValueError('image payload 只支持 image/png 与 image/jpeg')
        if not isinstance(b64, str) or not b64:
            raise ValueError('image payload 需要 base64')
        try:
            raw = base64.b64decode(b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError('image base64 不合法') from exc
        if not (1 <= len(raw) <= MAX_IMAGE_BYTES):
            raise ValueError('image 必须 ≤1MB')
        return self

    @property
    def contact_norm(self) -> str:
        return normalize_contact(self.contact)


class ResolveRequest(BaseModel):
    resolution: Literal['sent', 'not_sent', 'cancelled']
    note: str | None = Field(default=None, max_length=500)
