"""检查 09：3 条到期 + 2 条未到期，跑清理任务（独立子进程）。"""
from __future__ import annotations

import sys
import uuid

from _harness import Check, days, new_workspace, run_cleanup_process, seed_recording

from sqlalchemy import create_engine

from app.models import RecordingStatus


def main() -> int:
    c = Check("09_check_cleanup_due")
    ws = new_workspace("due")
    due = [
        seed_recording(ws, object_key=f"org-demo/site-demo/visit-demo/due-{i}", retention_until=days(-(i + 1)))
        for i in range(3)
    ]
    kept = [
        seed_recording(ws, object_key=f"org-demo/site-demo/visit-demo/keep-{i}", retention_until=days(i + 5))
        for i in range(2)
    ]
    c.note(f"due={[d[:8] for d in due]} kept={[k[:8] for k in kept]}")

    proc = run_cleanup_process(ws)
    c.note("--- 子进程 stderr ---")
    c.note(proc.stderr.strip())
    c.check(proc.returncode == 0, f"进程退出码 = {proc.returncode}（期望 0）")

    engine = create_engine(f"sqlite:///{(ws / 'sai.db').as_posix()}")
    with engine.connect() as conn:
        rows = conn.exec_driver_sql("SELECT id, status FROM sai_recording").fetchall()
        logs = conn.exec_driver_sql("SELECT result, error, deleted_at, object_key FROM cleanup_log").fetchall()
    engine.dispose()

    # SQLite 的 Uuid 列存 32 位十六进制，统一用 uuid.UUID 归一化后比较
    status_by_id = {uuid.UUID(str(r[0])): r[1] for r in rows}
    for rid in due:
        got = status_by_id[uuid.UUID(rid)]
        c.check(got == RecordingStatus.deleted.value, f"到期 {rid[:8]} status={got}")
    for rid in kept:
        got = status_by_id[uuid.UUID(rid)]
        c.check(got == RecordingStatus.transcribed.value, f"未到期 {rid[:8]} status={got}")

    c.check(len(logs) == 3, f"cleanup_log 新增 {len(logs)} 条（期望 3）")
    c.check(all(row[0] == "ok" for row in logs), f"result 全部为 ok: {[r[0] for r in logs]}")
    c.check(all(row[1] is None for row in logs), "ok 记录 error 为空")
    c.check(all(row[2] is not None for row in logs), "ok 记录 deleted_at 非空")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
