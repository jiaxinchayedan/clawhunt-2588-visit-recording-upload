"""测试夹具。

数据库：
- 默认 SQLite 临时文件库（create_all），不需要外部服务；
- 设置 SAI_TEST_DATABASE_URL（PostgreSQL）后改用该库：先跑 `alembic upgrade head` 建表
  （不调 create_all），每个用例开始前清空三张业务表。

对象存储：
- 默认本地文件系统桩 LocalPrivateBucket；
- 设置 SAI_TEST_STORAGE_ENDPOINT / SAI_TEST_STORAGE_ACCESS_KEY / SAI_TEST_STORAGE_SECRET_KEY
  后改用 S3PrivateBucket 连接真实 S3 兼容服务，每个会话建独立桶，结束后删除。

预签名密钥在测试内随机生成，不写死。
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool, StaticPool

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from app.config import Settings  # noqa: E402
from app.db import Base, make_session_factory  # noqa: E402
from app.iam import StaticIAMStub, UserContext  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import RecordingStatus, SaiRecording  # noqa: E402
from app.storage import ClientError, LocalPrivateBucket, build_bucket  # noqa: E402

ORG = "org-1"
SITE = "site-1"
VISIT = "visit-1"
UPLOADER = "user-uploader"
SUPERVISOR = "user-supervisor"
AUDITOR = "user-auditor"
STRANGER = "user-stranger"
OTHER_ORG = "user-other-org"

TEST_DATABASE_URL = os.environ.get("SAI_TEST_DATABASE_URL", "").strip()
USE_PG = TEST_DATABASE_URL.startswith("postgres")
TEST_STORAGE_ENDPOINT = os.environ.get("SAI_TEST_STORAGE_ENDPOINT", "").strip()
USE_S3 = bool(TEST_STORAGE_ENDPOINT)
STORAGE_REGION = os.environ.get("SAI_TEST_STORAGE_REGION", "us-east-1")
STORAGE_SSE = os.environ.get("SAI_TEST_STORAGE_SSE", "AES256")


def wav_bytes(payload: bytes = b"\x00" * 64) -> bytes:
    return b"RIFF" + (36 + len(payload)).to_bytes(4, "little") + b"WAVEfmt " + payload


def mp3_bytes() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 32


def aac_bytes() -> bytes:
    return b"\xFF\xF1\x50\x80\x02\x00\x00" + b"\x00" * 32


def m4a_bytes() -> bytes:
    return b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 32


class DeleteFailureBucket:
    """包装任意桶：可注入删除失败（抛 ClientError）。"""

    def __init__(self, inner, *, fail_on_call: int | None = None, fail_keys: set[str] | None = None) -> None:
        self._inner = inner
        self.fail_on_call = fail_on_call
        self.fail_keys = fail_keys or set()
        self.delete_calls: list[str] = []

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def delete(self, key: str) -> None:
        self.delete_calls.append(key)
        if key in self.fail_keys or (self.fail_on_call is not None and len(self.delete_calls) == self.fail_on_call):
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "模拟对象存储删除失败"}},
                "DeleteObject",
            )
        self._inner.delete(key)


def s3_admin_client():
    """测试用 S3 客户端：建桶、设策略、删桶。"""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=TEST_STORAGE_ENDPOINT,
        aws_access_key_id=os.environ["SAI_TEST_STORAGE_ACCESS_KEY"],
        aws_secret_access_key=os.environ["SAI_TEST_STORAGE_SECRET_KEY"],
        region_name=STORAGE_REGION,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def _alembic_upgrade_head(url: str) -> None:
    """在目标库上执行 alembic upgrade head，并核对版本号已到 head。"""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    env = dict(os.environ, SAI_DATABASE_URL=url)
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    print("== alembic upgrade head ==")
    print((proc.stdout or proc.stderr).strip())
    if proc.returncode != 0:
        raise RuntimeError(f"alembic upgrade head 失败（exit={proc.returncode}）：\n{proc.stdout}\n{proc.stderr}")

    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    with create_engine(url).connect() as conn:
        version = conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar()
    print(f"alembic_version={version} head={head}")
    assert version == head, f"迁移未到 head：{version} != {head}"


@pytest.fixture(scope="session")
def database_url(tmp_path_factory) -> str:
    """本次会话的数据库地址：PostgreSQL 用环境变量指定的库，否则用临时 SQLite 文件。

    用文件而不是内存库，是为了让清理任务入口（自己建引擎）也能连到同一份数据。
    """
    if USE_PG:
        return TEST_DATABASE_URL
    db_file = tmp_path_factory.mktemp("db") / "sai-test.db"
    return f"sqlite:///{db_file.as_posix()}"


@pytest.fixture(scope="session")
def engine(database_url: str):
    if USE_PG:
        _alembic_upgrade_head(database_url)
        eng = create_engine(database_url, poolclass=NullPool, future=True)
    else:
        eng = create_engine(
            database_url,
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


def _reset_tables(engine) -> None:
    """清空三张业务表，让每个用例从干净状态开始。"""
    with engine.begin() as conn:
        if engine.dialect.name == "postgresql":
            conn.exec_driver_sql("TRUNCATE TABLE cleanup_log, sai_recording_part, sai_recording")
        else:
            for table in ("cleanup_log", "sai_recording_part", "sai_recording"):
                conn.exec_driver_sql(f"DELETE FROM {table}")


@pytest.fixture
def session_factory(engine):
    _reset_tables(engine)
    return make_session_factory(engine)


@pytest.fixture
def db_url(database_url: str) -> str:
    return database_url


@pytest.fixture(scope="session")
def s3_bucket_name():
    """S3 模式：本次会话独享一个桶，结束后清空并删除。"""
    if not USE_S3:
        yield None
        return
    client = s3_admin_client()
    name = f"sai-test-{uuid.uuid4().hex[:12]}"
    client.create_bucket(Bucket=name)
    yield name
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=name):
        objects = [{"Key": obj["Key"]} for obj in page.get("Contents", [])]
        if objects:
            client.delete_objects(Bucket=name, Delete={"Objects": objects})
    client.delete_bucket(Bucket=name)


@pytest.fixture
def settings(tmp_path: Path, database_url: str, s3_bucket_name: str | None) -> Settings:
    return Settings(
        database_url=database_url,
        storage_endpoint=TEST_STORAGE_ENDPOINT,
        storage_access_key=os.environ.get("SAI_TEST_STORAGE_ACCESS_KEY", "") if USE_S3 else "",
        storage_secret_key=os.environ.get("SAI_TEST_STORAGE_SECRET_KEY", "") if USE_S3 else "",
        storage_bucket=s3_bucket_name or "test-bucket",
        storage_region=STORAGE_REGION,
        storage_sse=STORAGE_SSE,
        storage_local_root=str(tmp_path / "storage"),
        storage_public_read=False,
        retention_days=30,
        presign_secret=secrets.token_urlsafe(32),  # 测试内随机生成，不写死密钥
        presign_ttl_seconds=600,
        cleanup_log_path=str(tmp_path / "logs" / "cleanup.jsonl"),
    )


@pytest.fixture
def storage_env(settings: Settings) -> dict[str, str]:
    """给子进程 / 清理任务入口用的存储环境变量。"""
    return {
        "SAI_STORAGE_ENDPOINT": settings.storage_endpoint,
        "SAI_STORAGE_ACCESS_KEY": settings.storage_access_key,
        "SAI_STORAGE_SECRET_KEY": settings.storage_secret_key,
        "SAI_STORAGE_BUCKET": settings.storage_bucket,
        "SAI_STORAGE_REGION": settings.storage_region,
        "SAI_STORAGE_SSE": settings.storage_sse,
        "SAI_STORAGE_LOCAL_ROOT": settings.storage_local_root,
        "SAI_CLEANUP_LOG_PATH": settings.cleanup_log_path,
    }


@pytest.fixture
def bucket(settings: Settings):
    """按配置构造桶：S3 模式连真实服务，否则本地桩。"""
    return build_bucket(settings)


@pytest.fixture
def local_bucket(settings: Settings) -> LocalPrivateBucket:
    return LocalPrivateBucket(
        root=settings.storage_local_root,
        bucket="test-bucket",
        sse=settings.storage_sse,
        public_read=False,
    )


@pytest.fixture
def failing_bucket(bucket) -> DeleteFailureBucket:
    """第 2 次删除抛 ClientError 的桶包装。"""
    return DeleteFailureBucket(bucket, fail_on_call=2)


@pytest.fixture
def iam() -> StaticIAMStub:
    """IAM 四角色桩：上传人 / 主管 / 审计 / 其他人（外加一个跨 org 的人）。"""
    users = {
        UPLOADER: UserContext(UPLOADER, ORG, SITE, frozenset({"sales"})),
        SUPERVISOR: UserContext(SUPERVISOR, ORG, SITE, frozenset({"sales_manager"})),
        AUDITOR: UserContext(AUDITOR, ORG, SITE, frozenset({"auditor"})),
        STRANGER: UserContext(STRANGER, ORG, SITE, frozenset({"sales"})),
        OTHER_ORG: UserContext(OTHER_ORG, "org-2", SITE, frozenset({"sales"})),
    }
    return StaticIAMStub(users, supervisors={UPLOADER: {SUPERVISOR}})


@pytest.fixture
def client(settings, bucket, iam, session_factory) -> TestClient:
    app = create_app(
        settings=settings,
        bucket=bucket,
        iam_factory=lambda headers: iam,
        session_factory=session_factory,
    )
    return TestClient(app)


def auth(user_id: str) -> dict[str, str]:
    return {"X-User-Id": user_id}


def fetch_presigned(client: TestClient, url: str):
    """取回预签名链接：相对路径走 TestClient；存储服务签发的绝对 URL 直连存储服务。"""
    if url.startswith("http://") or url.startswith("https://"):
        import httpx

        return httpx.get(url, timeout=30)
    return client.get(url)


def upload(
    client: TestClient,
    *,
    data: bytes,
    filename: str = "visit.m4a",
    user_id: str = UPLOADER,
    visit_id: str = VISIT,
    duration_sec: int = 120,
    chunk_size: int | None = None,
):
    """按 chunk_size 切片上传，返回所有分片响应。"""
    chunk_size = chunk_size or len(data)
    parts = [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)] or [b""]
    responses = []
    upload_id = None
    for index, part in enumerate(parts):
        form = {
            "chunk_index": str(index),
            "total_chunks": str(len(parts)),
            "duration_sec": str(duration_sec),
        }
        if upload_id:
            form["upload_id"] = upload_id
        resp = client.post(
            f"/api/sai/visits/{visit_id}/recordings",
            files={"chunk": (filename, part, "application/octet-stream")},
            data=form,
            headers=auth(user_id),
        )
        responses.append(resp)
        if resp.status_code in (200, 202):
            upload_id = resp.json().get("upload_id", upload_id)
    return responses


def seed_recording(
    session_factory,
    bucket,
    *,
    object_key: str = "org-1/site-1/visit-1/00000000-0000-4000-8000-000000000001",
    created_by: str = UPLOADER,
    status: RecordingStatus = RecordingStatus.transcribed,
    retention_until: datetime | None = None,
    with_object: bool = True,
) -> str:
    now = datetime(2026, 12, 13, tzinfo=timezone.utc)
    with session_factory() as session:
        rec = SaiRecording(
            org_id=ORG,
            site_id=SITE,
            visit_id=VISIT,
            object_key=object_key,
            duration_sec=120,
            size_bytes=len(wav_bytes()),
            format="wav",
            sha256="0" * 64,
            status=status,
            retention_until=retention_until,
            uploader_id=created_by,
            supervisor_id=SUPERVISOR,
            created_at=now,
            created_by=created_by,
            updated_at=now,
        )
        session.add(rec)
        session.commit()
        rec_id = str(rec.id)
    if with_object:
        bucket.put(object_key, wav_bytes())
    return rec_id


def past(days: int = 1) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)
