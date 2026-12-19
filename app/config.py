"""配置。全部从环境变量读取；密钥没有默认值，缺失或非法即启动失败。"""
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

# 服务端加密算法：S3 兼容服务的 SSE-S3（AES256）与 SSE-KMS（aws:kms）
SSE_ALGORITHMS = ("AES256", "aws:kms")

PRESIGN_SECRET_ENV = "SAI_PRESIGN_SECRET"
STORAGE_ENDPOINT_ENV = "SAI_STORAGE_ENDPOINT"
STORAGE_ACCESS_KEY_ENV = "SAI_STORAGE_ACCESS_KEY"
STORAGE_SECRET_KEY_ENV = "SAI_STORAGE_SECRET_KEY"


class ConfigError(RuntimeError):
    """配置缺失或非法。启动阶段抛出，不允许带着默认值继续运行。"""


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
        raise ConfigError(f"环境变量 {name} 必须是整数，当前值={raw!r}") from exc


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _require_env(name: str) -> str:
    """密钥只从环境变量读取：未设置或为空即报错，代码里不保留任何默认密钥。"""
    value = os.environ.get(name, "")
    if value.strip() == "":
        raise ConfigError(f"缺少必需的环境变量 {name}：密钥只从环境变量读取，不提供默认值")
    return value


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
    storage_sse_kms_key_id: str = ""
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
    presign_secret = _require_env(PRESIGN_SECRET_ENV)

    endpoint = _env_str(STORAGE_ENDPOINT_ENV, "")
    access_key = _env_str(STORAGE_ACCESS_KEY_ENV, "")
    secret_key = _env_str(STORAGE_SECRET_KEY_ENV, "")
    has_endpoint = endpoint != ""
    has_any_key = access_key != "" or secret_key != ""
    if has_endpoint and not (access_key and secret_key):
        raise ConfigError(
            f"已设置 {STORAGE_ENDPOINT_ENV}，必须同时设置 {STORAGE_ACCESS_KEY_ENV} 与 {STORAGE_SECRET_KEY_ENV}"
        )
    if has_any_key and not has_endpoint:
        raise ConfigError(
            f"已设置对象存储密钥但缺少 {STORAGE_ENDPOINT_ENV}；本地桩不读取密钥，请补全端点或清空密钥"
        )

    sse = _env_str("SAI_STORAGE_SSE", "AES256")
    if sse not in SSE_ALGORITHMS:
        raise ConfigError(f"环境变量 SAI_STORAGE_SSE 只能是 {' / '.join(SSE_ALGORITHMS)}，当前值={sse!r}")
    if _env_bool("SAI_STORAGE_PUBLIC_READ", False):
        raise ConfigError("桶禁止公开读：SAI_STORAGE_PUBLIC_READ 必须为 false")

    return Settings(
        database_url=_env_str("SAI_DATABASE_URL", "sqlite:///./sai.db"),
        storage_endpoint=endpoint,
        storage_access_key=access_key,
        storage_secret_key=secret_key,
        storage_bucket=_env_str("SAI_STORAGE_BUCKET", "sai-recordings"),
        storage_region=_env_str("SAI_STORAGE_REGION", "cn-north-1"),
        storage_sse=sse,
        storage_local_root=_env_str("SAI_STORAGE_LOCAL_ROOT", "./var/storage"),
        storage_public_read=False,
        retention_days=_env_int("SAI_RECORDING_RETENTION_DAYS", DEFAULT_RETENTION_DAYS),
        presign_secret=presign_secret,
        presign_ttl_seconds=_env_int("SAI_PRESIGN_TTL_SECONDS", DEFAULT_PRESIGN_TTL_SECONDS),
        cleanup_log_path=_env_str("SAI_CLEANUP_LOG_PATH", "./var/logs/cleanup.jsonl"),
        storage_sse_kms_key_id=_env_str("SAI_STORAGE_SSE_KMS_KEY_ID", ""),
    )
