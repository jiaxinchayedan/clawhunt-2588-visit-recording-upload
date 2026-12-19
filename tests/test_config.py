"""配置与密钥：只从环境变量读取，缺失即启动失败（修复项 3）。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.config import ConfigError, load_settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
SOURCE_FILES = sorted((REPO_ROOT / "app").rglob("*.py"))


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """每个用例从干净的 SAI_* 环境开始。"""
    for name in list(os.environ):
        if name.startswith("SAI_"):
            monkeypatch.delenv(name, raising=False)


def test_missing_presign_secret_fails_startup():
    with pytest.raises(ConfigError) as exc:
        load_settings()
    assert "SAI_PRESIGN_SECRET" in str(exc.value)


def test_blank_presign_secret_fails_startup(monkeypatch):
    monkeypatch.setenv("SAI_PRESIGN_SECRET", "   ")
    with pytest.raises(ConfigError):
        load_settings()


def test_app_startup_fails_without_secret():
    """未设置密钥时启动即报错：应用工厂在构造阶段抛错，不带着默认密钥运行。"""
    with pytest.raises(ConfigError):
        create_app()


def test_no_default_secret_in_source():
    """代码里不保留任何默认预签名密钥。"""
    for path in SOURCE_FILES:
        text = path.read_text(encoding="utf-8")
        assert "DEV_PRESIGN_SECRET" not in text, path
        assert "dev-only-insecure" not in text, path


def test_endpoint_without_keys_fails(monkeypatch):
    monkeypatch.setenv("SAI_PRESIGN_SECRET", "x" * 32)
    monkeypatch.setenv("SAI_STORAGE_ENDPOINT", "http://127.0.0.1:9000")
    with pytest.raises(ConfigError):
        load_settings()


def test_keys_without_endpoint_fail(monkeypatch):
    monkeypatch.setenv("SAI_PRESIGN_SECRET", "x" * 32)
    monkeypatch.setenv("SAI_STORAGE_ACCESS_KEY", "ak")
    monkeypatch.setenv("SAI_STORAGE_SECRET_KEY", "sk")
    with pytest.raises(ConfigError):
        load_settings()


def test_public_read_bucket_fails(monkeypatch):
    monkeypatch.setenv("SAI_PRESIGN_SECRET", "x" * 32)
    monkeypatch.setenv("SAI_STORAGE_PUBLIC_READ", "true")
    with pytest.raises(ConfigError):
        load_settings()


def test_settings_come_from_env(monkeypatch):
    monkeypatch.setenv("SAI_PRESIGN_SECRET", "s" * 40)
    monkeypatch.setenv("SAI_STORAGE_ENDPOINT", "http://127.0.0.1:9000")
    monkeypatch.setenv("SAI_STORAGE_ACCESS_KEY", "ak")
    monkeypatch.setenv("SAI_STORAGE_SECRET_KEY", "sk")
    monkeypatch.setenv("SAI_STORAGE_BUCKET", "b")
    monkeypatch.setenv("SAI_RECORDING_RETENTION_DAYS", "7")
    settings = load_settings()
    assert settings.presign_secret == "s" * 40
    assert settings.storage_endpoint == "http://127.0.0.1:9000"
    assert settings.storage_access_key == "ak"
    assert settings.storage_secret_key == "sk"
    assert settings.storage_sse == "AES256"
    assert settings.retention_days == 7
    assert settings.presign_ttl_seconds == 600
