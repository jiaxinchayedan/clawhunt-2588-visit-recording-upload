"""测试夹具：SQLite 内存库 + 本地私有桶接口桩（含删除失败注入）+ 内存 IAM 四角色桩。"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.db import Base, make_session_factory  # noqa: E402
from app.iam import StaticIAMStub, UserContext  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import RecordingStatus, SaiRecording  # noqa: E402
from app.storage import ClientError, LocalPrivateBucket  # noqa: E402

ORG = "org-1"
SITE = "site-1"
VISIT = "visit-1"
UPLOADER = "user-uploader"
SUPERVISOR = "user-supervisor"
AUDITOR = "user-auditor"
STRANGER = "user-stranger"
OTHER_ORG = "user-other-org"


def wav_bytes(payload: bytes = b"\x00" * 64) -> bytes:
    return b"RIFF" + (36 + len(payload)).to_bytes(4, "little") + b"WAVEfmt " + payload


def mp3_bytes() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 32


def aac_bytes() -> bytes:
    return b"\xFF\xF1\x50\x80\x02\x00\x00" + b"\x00" * 32


def m4a_bytes() -> bytes:
    return b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 32


class DeleteFailureBucket(LocalPrivateBucket):
    """对象存储桩：可注入删除失败（抛 ClientError）。"""

    def __init__(self, *args, fail_on_call: int | None = None, fail_keys: set[str] | None = None, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.fail_on_call = fail_on_call
        self.fail_keys = fail_keys or set()
        self.delete_calls: list[str] = []

    def delete(self, key: str) -> None:
        self.delete_calls.append(key)
        if key in self.fail_keys or (self.fail_on_call is not None and len(self.delete_calls) == self.fail_on_call):
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "模拟对象存储删除失败"}},
                "DeleteObject",
            )
        super().delete(key)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url="sqlite://",
        storage_endpoint="",
        storage_access_key="",
        storage_secret_key="",
        storage_bucket="test-bucket",
        storage_region="cn-north-1",
        storage_sse="AES256",
        storage_local_root=str(tmp_path / "storage"),
        storage_public_read=False,
        retention_days=30,
        presign_secret="test-presign-secret",
        presign_ttl_seconds=600,
        cleanup_log_path=str(tmp_path / "logs" / "cleanup.jsonl"),
    )


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    return make_session_factory(engine)


@pytest.fixture
def bucket(settings: Settings) -> LocalPrivateBucket:
    return LocalPrivateBucket(
        root=settings.storage_local_root,
        bucket=settings.storage_bucket,
        sse=settings.storage_sse,
        public_read=False,
    )


@pytest.fixture
def failing_bucket(settings: Settings) -> DeleteFailureBucket:
    """第 2 次删除抛 ClientError 的对象存储桩。"""
    return DeleteFailureBucket(
        root=settings.storage_local_root,
        bucket=settings.storage_bucket,
        sse=settings.storage_sse,
        public_read=False,
        fail_on_call=2,
    )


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
