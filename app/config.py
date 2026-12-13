"""配置。全部从环境变量读取，不接受硬编码密钥。"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass

logger = logging.getLogger("sai.config")

# 订单约定的业务上限
MAX_RECORDING_BYTES = 500 * 1024 * 1024  # 500 MB
MAX_DURATION_SEC = 180 * 60  # 180 分钟
CHUNK_BYTES = 5 * 1024 * 1024  # 每片 5 MB
DEFAULT_RETENTION_DAYS = 30
DEFAULT_PRESIGN_TTL_SECONDS = 600  # 10 分钟

DEV_PRESIGN_SECRET = "dev-only-insecure-presign-secret"


def _env_str(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or value == "" else value


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:  # 配置错误必须在启动时炸掉，而不是静默用默认值
        raise RuntimeError(f"环境变量 {name} 必须是整数，当前值={raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str
    storage_endpoint: str
    storage_access_key: str
    storage_secret_key: str
    storage_bucket: str
    storage_region: str
    storage_sse: str
    storage_local_root: str
    storage_public_read: bool
    retention_days: int
    presign_secret: str
    presign_ttl_seconds: int
    cleanup_log_path: str
    max_recording_bytes: int = MAX_RECORDING_BYTES
    max_duration_sec: int = MAX_DURATION_SEC
    chunk_bytes: int = CHUNK_BYTES

    def supervisor_map(self) -> dict[str, set[str]]:
        """IAM 接口桩的主管关系：{user_id: {其主管 user_id}}。"""
        raw = os.environ.get("SAI_IAM_SUPERVISOR_MAP", "")
        if not raw:
            return {}
        data = json.loads(raw)
        return {str(k): {str(v) for v in vs} for k, vs in data.items()}


def load_settings() -> Settings:
    secret = _env_str("SAI_PRESIGN_SECRET", "")
    if not secret:
        logger.warning("SAI_PRESIGN_SECRET 未设置，使用仅限本地开发的默认值")
        secret = DEV_PRESIGN_SECRET
    return Settings(
        database_url=_env_str("SAI_DATABASE_URL", "sqlite:///./sai.db"),
        storage_endpoint=_env_str("SAI_STORAGE_ENDPOINT", ""),
        storage_access_key=_env_str("SAI_STORAGE_ACCESS_KEY", ""),
        storage_secret_key=_env_str("SAI_STORAGE_SECRET_KEY", ""),
        storage_bucket=_env_str("SAI_STORAGE_BUCKET", "sai-recordings"),
        storage_region=_env_str("SAI_STORAGE_REGION", "cn-north-1"),
        storage_sse=_env_str("SAI_STORAGE_SSE", "AES256"),
        storage_local_root=_env_str("SAI_STORAGE_LOCAL_ROOT", "./var/storage"),
        storage_public_read=_env_bool("SAI_STORAGE_PUBLIC_READ", False),
        retention_days=_env_int("SAI_RECORDING_RETENTION_DAYS", DEFAULT_RETENTION_DAYS),
        presign_secret=secret,
        presign_ttl_seconds=_env_int("SAI_PRESIGN_TTL_SECONDS", DEFAULT_PRESIGN_TTL_SECONDS),
        cleanup_log_path=_env_str("SAI_CLEANUP_LOG_PATH", "./var/logs/cleanup.jsonl"),
    )
