"""时间源。所有时间统一使用 UTC。

测试通过 monkeypatch `app.clock.now_utc` 冻结时间，不依赖 freezegun。
"""
from __future__ import annotations

from datetime import datetime, timezone


def now_utc() -> datetime:
    """当前 UTC 时间（带时区）。"""
    return datetime.now(timezone.utc)
