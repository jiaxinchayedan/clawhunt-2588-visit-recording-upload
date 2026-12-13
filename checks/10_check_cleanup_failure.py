"""检查 10：第 2 条删除抛 ClientError —— 失败不中断，最终退出码 1 且有 ERROR 告警。"""
from __future__ import annotations

import sys
import uuid

from _harness import Check, days, new_workspace, run_cleanup_process, seed_recording

from sqlalchemy import create_engine


def main() -> int:
    c = Check("10_check_cleanup_failure")
    ws = new_workspace("fail")
    # retention_until 递增 → 处理顺序即 due-0, due-1, due-2
    ids = [
        seed_recording(ws, object_key=f"org-demo/site-demo/visit-demo/due-{i}", retention_until=days(-(3 - i)))
        for i in range(3)
    ]
    keys = [f"org-demo/site-demo/visit-demo/due-{i}" for i in range(3)]

    proc = run_cleanup_process(ws, fail_on_call=2)
    c.note("--- 子进程 stderr ---")
    c.note(proc.stderr.strip())
    c.check(proc.returncode == 1, f"进程退出码 = {proc.returncode}（期望 1）")
    c.check("ERROR" in proc.stderr, "日志含 ERROR 级别")
    c.check(keys[1] in proc.stderr, f"ERROR 日志提及失败的 object_key={keys[1]}")

    engine = create_engine(f"sqlite:///{(ws / 'sai.db').as_posix()}")
    with engine.connect() as conn:
        rows = conn.exec_driver_sql("SELECT id, status FROM sai_recording").fetchall()
        logs = conn.exec_driver_sql("SELECT object_key, result, error, deleted_at FROM cleanup_log").fetchall()
    engine.dispose()

    # SQLite 的 Uuid 列存 32 位十六进制，统一用 uuid.UUID 归一化后比较
    status_by_id = {uuid.UUID(str(r[0])): r[1] for r in rows}
    s0, s1, s2 = (status_by_id[uuid.UUID(i)] for i in ids)
    c.check(s0 == "deleted", f"第 1 条 status={s0}（期望 deleted）")
    c.check(s1 == "transcribed", f"第 2 条 status={s1}（保持原状态）")
    c.check(s2 == "deleted", f"第 3 条 status={s2}（失败不中断）")

    c.check(len(logs) == 3, f"cleanup_log 行数 = {len(logs)}（期望 3）")
    by_key = {row[0]: row for row in logs}
    failed = by_key[keys[1]]
    c.check(failed[1] == "failed", f"第 2 条 result={failed[1]}")
    c.check(bool(failed[2]), f"第 2 条 error 非空: {failed[2]}")
    c.check(failed[3] is None, "失败记录 deleted_at 为空")
    c.check(by_key[keys[0]][1] == "ok" and by_key[keys[2]][1] == "ok", "第 1、3 条 result=ok")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
