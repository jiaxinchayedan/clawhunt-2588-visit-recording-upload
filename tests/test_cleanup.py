"""保留期清理任务测试（含验收标准 2、3）。"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import create_engine, select

from app.db import Base
from app.models import CleanupLog, RecordingStatus, SaiRecording
from app.storage import LocalPrivateBucket, StorageError
from app.tasks import cleanup as cleanup_module
from app.tasks.cleanup import run_cleanup
from tests.conftest import ORG, SITE, UPLOADER, VISIT, past, seed_recording


def _read_log(path: str) -> list[dict]:
    file = Path(path)
    if not file.exists():
        return []
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_expired_recording_is_deleted_and_logged(session_factory, bucket, settings):
    """验收标准 2：到期录音在定时任务运行后被删除，状态为 deleted，清理日志有记录。"""
    key = "org-1/site-1/visit-1/00000000-0000-4000-8000-0000000000aa"
    rec_id = seed_recording(session_factory, bucket, object_key=key, retention_until=past(1))

    with session_factory() as session:
        result = run_cleanup(session, bucket, now=datetime.now(timezone.utc), log_path=settings.cleanup_log_path)

    assert result.scanned == 1
    assert result.deleted == [rec_id]
    assert result.failed == []

    with session_factory() as session:
        rec = session.get(SaiRecording, uuid.UUID(rec_id))
        assert rec.status is RecordingStatus.deleted
        assert rec.deleted_at is not None
        rows = session.scalars(select(CleanupLog)).all()
        assert len(rows) == 1
        assert rows[0].result == "ok"
        assert rows[0].error is None
        assert rows[0].deleted_at is not None
        assert rows[0].object_key == key

    assert bucket.head(key) is None
    entries = _read_log(settings.cleanup_log_path)
    assert any(e["action"] == "deleted" and e["recording_id"] == rec_id for e in entries)


def test_three_due_two_not_due(session_factory, bucket, settings):
    """合同证据：3 条到期 + 2 条未到期。"""
    now = datetime.now(timezone.utc)
    due_ids = [
        seed_recording(
            session_factory,
            bucket,
            object_key=f"org-1/site-1/visit-1/due-{i}",
            retention_until=now - timedelta(days=i + 1),
        )
        for i in range(3)
    ]
    kept_ids = [
        seed_recording(
            session_factory,
            bucket,
            object_key=f"org-1/site-1/visit-1/keep-{i}",
            retention_until=now + timedelta(days=i + 5),
        )
        for i in range(2)
    ]

    with session_factory() as session:
        result = run_cleanup(session, bucket, now=now, log_path=settings.cleanup_log_path)

    assert result.scanned == 3
    assert sorted(result.deleted) == sorted(due_ids)
    assert result.failed == []

    with session_factory() as session:
        for rid in due_ids:
            rec = session.get(SaiRecording, uuid.UUID(rid))
            assert rec.status is RecordingStatus.deleted
        for rid in kept_ids:
            rec = session.get(SaiRecording, uuid.UUID(rid))
            assert rec.status is RecordingStatus.transcribed
        rows = session.scalars(select(CleanupLog)).all()
        assert len(rows) == 3
        assert all(r.result == "ok" and r.deleted_at is not None for r in rows)


def test_missing_object_is_marked_deleted_without_alert(session_factory, bucket, settings, caplog):
    rec_id = seed_recording(
        session_factory,
        bucket,
        object_key="org-1/site-1/visit-1/00000000-0000-4000-8000-0000000000cc",
        retention_until=past(2),
        with_object=False,
    )
    with caplog.at_level(logging.INFO, logger="sai.cleanup"):
        with session_factory() as session:
            result = run_cleanup(
                session, bucket, now=datetime.now(timezone.utc), log_path=settings.cleanup_log_path
            )
    assert result.already_gone == [rec_id]
    assert result.failed == []
    assert "ALERT" not in caplog.text
    with session_factory() as session:
        assert session.get(SaiRecording, uuid.UUID(rec_id)).status is RecordingStatus.deleted


def test_delete_failure_alerts_and_keeps_status(session_factory, bucket, settings, caplog, monkeypatch):
    key = "org-1/site-1/visit-1/00000000-0000-4000-8000-0000000000dd"
    rec_id = seed_recording(session_factory, bucket, object_key=key, retention_until=past(1))

    def boom(_key: str) -> None:
        raise StorageError("模拟对象存储删除失败")

    monkeypatch.setattr(bucket, "delete", boom)
    with caplog.at_level(logging.ERROR, logger="sai.cleanup"):
        with session_factory() as session:
            result = run_cleanup(
                session, bucket, now=datetime.now(timezone.utc), log_path=settings.cleanup_log_path
            )

    assert result.failed == [rec_id]
    assert "ALERT" in caplog.text
    assert key in caplog.text
    with session_factory() as session:
        rec = session.get(SaiRecording, uuid.UUID(rec_id))
        assert rec.status is RecordingStatus.transcribed  # 失败不得被标成 deleted
        rows = session.scalars(select(CleanupLog)).all()
        assert len(rows) == 1
        assert rows[0].result == "failed"
        assert rows[0].error
        assert rows[0].deleted_at is None


def test_delete_failure_raises_non_zero_exit(tmp_path, monkeypatch, caplog):
    """验收标准 3：模拟对象存储删除失败时产生告警日志，任务退出码非零。"""
    db_path = tmp_path / "sai.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    monkeypatch.setenv("SAI_DATABASE_URL", db_url)
    monkeypatch.setenv("SAI_STORAGE_LOCAL_ROOT", str(tmp_path / "storage"))
    monkeypatch.setenv("SAI_STORAGE_BUCKET", "test-bucket")
    monkeypatch.setenv("SAI_CLEANUP_LOG_PATH", str(tmp_path / "logs" / "cleanup.jsonl"))
    monkeypatch.setenv("SAI_PRESIGN_SECRET", "test-secret")

    engine = create_engine(db_url)
    Base.metadata.create_all(engine)
    now = datetime.now(timezone.utc)
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO sai_recording (id, org_id, site_id, visit_id, object_key, duration_sec,"
            " size_bytes, format, sha256, status, retention_until, uploader_id, created_at, created_by, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(uuid.uuid4()),
                ORG,
                SITE,
                VISIT,
                "org-1/site-1/visit-1/fail",
                120,
                10,
                "wav",
                "0" * 64,
                RecordingStatus.transcribed.value,
                (now - timedelta(days=1)).isoformat(),
                UPLOADER,
                now.isoformat(),
                UPLOADER,
                now.isoformat(),
            ),
        )
    engine.dispose()

    class FailingBucket(LocalPrivateBucket):
        def delete(self, key: str) -> None:
            raise StorageError("模拟对象存储删除失败")

    monkeypatch.setattr(cleanup_module, "LocalPrivateBucket", FailingBucket)

    with caplog.at_level(logging.ERROR, logger="sai.cleanup"):
        exit_code = cleanup_module.main([])

    assert exit_code != 0
    assert "ALERT" in caplog.text
    assert "org-1/site-1/visit-1/fail" in caplog.text
    entries = _read_log(str(tmp_path / "logs" / "cleanup.jsonl"))
    assert any(e["action"] == "delete_failed" for e in entries)

    engine = create_engine(db_url)
    with engine.connect() as conn:
        row = conn.exec_driver_sql("SELECT status FROM sai_recording").fetchone()
    engine.dispose()
    assert row[0] != RecordingStatus.deleted.value
