"""下载预签名：HMAC-SHA256 签名 + 过期时间，10 分钟有效。

真实对象存储的预签名 URL 由存储服务签发；本实现是等价语义的本地实现，
对接点见 README。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import datetime, timezone

from app.clock import now_utc


class PresignError(Exception):
    pass


class PresignExpired(PresignError):
    pass


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(secret: str, payload: str) -> str:
    return _b64e(hmac.new(secret.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).digest())


def issue(secret: str, *, recording_id: str, object_key: str, user_id: str, ttl_seconds: int, now: datetime | None = None) -> tuple[str, datetime]:
    now = now or now_utc()
    expires_at = datetime.fromtimestamp(now.timestamp() + ttl_seconds, tz=timezone.utc)
    payload = _b64e(
        json.dumps(
            {"r": recording_id, "k": object_key, "u": user_id, "e": int(expires_at.timestamp())},
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    )
    return f"{payload}.{_sign(secret, payload)}", expires_at


def verify(secret: str, token: str, *, now: datetime | None = None) -> dict:
    now = now or now_utc()
    try:
        payload, signature = token.split(".", 1)
    except ValueError as exc:
        raise PresignError("签名格式非法") from exc
    if not hmac.compare_digest(_sign(secret, payload), signature):
        raise PresignError("签名校验失败")
    try:
        data = json.loads(_b64d(payload))
    except Exception as exc:  # noqa: BLE001
        raise PresignError("签名载荷非法") from exc
    if int(data["e"]) < int(now.timestamp()):
        raise PresignExpired("预签名链接已过期")
    return data
