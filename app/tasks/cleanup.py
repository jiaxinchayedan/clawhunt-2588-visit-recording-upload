"""每日保留期清理任务。

用法：python -m app.tasks.cleanup
退出码：0 = 全部成功；1 = 存在删除失败（已写 cleanup_log 与 ERROR 告警日志）。

每处理一条到期录音写一行 cleanup_log：
- result=ok     对象已删除，deleted_at 非空；
- result=failed 删除失败，error 非空，录音保持原状态，任务继续但最终退出码非零。
"""
from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.clock import now_utc
from app.config import Settings, load_settings
from app.db import Base, make_session_factory
from app.models import CleanupLog, RecordingStatus, SaiRecording
from app.storage import LocalPrivateBucket, ObjectNotFound, PrivateBucket

logger = logging.getLogger("sai.cleanup")

RESULT_OK = "ok"
RESULT_FAILED = "failed"


@dataclass
class CleanupResult:
    scanned: int = 0
    deleted: list[str] = field(default_factory=list)
    already_gone: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def _append_log(log_path: str, entry: dict) -> None:
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _write_row(
    session: Session,
    rec: SaiRecording,
    *,
    result: str,
    error: str | None,
    now: datetime,
    created_by: str,
) -> None:
    session.add(
        CleanupLog(
            org_id=rec.org_id,
            site_id=rec.site_id,
            created_at=now,
            created_by=created_by,
            updated_at=now,
            deleted_at=now if result == RESULT_OK else None,
            recording_id=rec.id,
            object_key=rec.object_key,
            result=result,
            error=error,
        )
    )


def run_cleanup(
    session: Session,
    bucket: PrivateBucket,
    *,
    now: datetime,
    log_path: str,
    created_by: str = "system:cleanup",
) -> CleanupResult:
    """清理 retention_until 已到期且尚未删除的录音对象，逐条写 cleanup_log。"""
    result = CleanupResult()
    stmt = (
        select(SaiRecording)
        .where(SaiRecording.deleted_at.is_(None))
        .where(SaiRecording.status != RecordingStatus.deleted)
        .where(SaiRecording.retention_until.is_not(None))
        .where(SaiRecording.retention_until <= now)
        .order_by(SaiRecording.retention_until)
    )
    for rec in session.scalars(stmt):
        result.scanned += 1
        rid = str(rec.id)
        try:
            bucket.delete(rec.object_key)
        except ObjectNotFound:
            # 对象已不在：不算失败，仍标记为 deleted
            result.already_gone.append(rid)
            logger.warning("对象已不存在，按已删除处理 recording_id=%s key=%s", rid, rec.object_key)
            _append_log(log_path, {"action": "already_gone", "recording_id": rid, "object_key": rec.object_key, "at": now.isoformat()})
        except Exception as exc:  # noqa: BLE001 - 任何删除失败都必须告警，不能静默跳过
            result.failed.append(rid)
            logger.error(
                "ALERT 录音保留期清理失败 recording_id=%s object_key=%s error=%r",
                rid,
                rec.object_key,
                exc,
            )
            _write_row(session, rec, result=RESULT_FAILED, error=repr(exc), now=now, created_by=created_by)
            session.commit()
            _append_log(
                log_path,
                {"action": "delete_failed", "recording_id": rid, "object_key": rec.object_key, "error": repr(exc), "at": now.isoformat()},
            )
            continue
        rec.status = RecordingStatus.deleted
        rec.deleted_at = now
        rec.updated_at = now
        _write_row(session, rec, result=RESULT_OK, error=None, now=now, created_by=created_by)
        session.commit()
        result.deleted.append(rid)
        _append_log(log_path, {"action": "deleted", "recording_id": rid, "object_key": rec.object_key, "at": now.isoformat()})
        logger.info("录音已按保留期删除 recording_id=%s object_key=%s", rid, rec.object_key)

    _append_log(
        log_path,
        {
            "action": "summary",
            "at": now.isoformat(),
            "scanned": result.scanned,
            "deleted": len(result.deleted),
            "already_gone": len(result.already_gone),
            "failed": len(result.failed),
        },
    )
    return result


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings: Settings = load_settings()
    engine = create_engine(settings.database_url)
    Base.metadata.create_all(engine)
    session_factory: sessionmaker[Session] = make_session_factory(engine)
    bucket: PrivateBucket = LocalPrivateBucket(
        root=settings.storage_local_root,
        bucket=settings.storage_bucket,
        sse=settings.storage_sse,
        public_read=settings.storage_public_read,
    )
    with session_factory() as session:
        result = run_cleanup(session, bucket, now=now_utc(), log_path=settings.cleanup_log_path)
    logger.info(
        "清理完成 scanned=%d deleted=%d already_gone=%d failed=%d",
        result.scanned,
        len(result.deleted),
        len(result.already_gone),
        len(result.failed),
    )
    return 1 if result.failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
