"""检查 05：分片断点续传 + (upload_id, part_no) 唯一索引防重传。"""
from __future__ import annotations

import hashlib
import sys

from _harness import UPLOADER, VISIT, Check, auth, build, m4a_bytes, new_workspace, post_chunk

from sqlalchemy import select, text

from app.models import SaiRecordingPart


def main() -> int:
    c = Check("05_check_chunk_resume")
    ws = new_workspace("resume")
    ctx = build(ws)
    data = m4a_bytes() + b"\x00" * 3000
    size = 1024
    parts = [data[i : i + size] for i in range(0, len(data), size)]

    first = post_chunk(ctx.client, data=parts[0], filename="visit.m4a", chunk_index=0,
                       total_chunks=len(parts), duration_sec=90)
    c.check(first.status_code == 200, f"首片 HTTP {first.status_code}（未到齐）")
    upload_id = first.json()["upload_id"]

    status = ctx.client.get(f"/api/sai/visits/{VISIT}/recordings/uploads/{upload_id}", headers=auth(UPLOADER))
    c.check(status.json()["received_chunks"] == [0], f"已收分片={status.json()['received_chunks']}")

    again = post_chunk(ctx.client, data=parts[0], filename="visit.m4a", chunk_index=0,
                       total_chunks=len(parts), duration_sec=90, upload_id=upload_id)
    c.check(again.status_code == 200 and again.json()["chunk_written"] is False,
            "重发第 0 片被识别为重传（chunk_written=false）")

    last = None
    for index in range(1, len(parts)):
        last = post_chunk(ctx.client, data=parts[index], filename="visit.m4a", chunk_index=index,
                          total_chunks=len(parts), duration_sec=90, upload_id=upload_id)
    c.check(last.status_code == 202, f"末片 HTTP {last.status_code}")
    c.check(last.json()["sha256"] == hashlib.sha256(data).hexdigest(), "合并后 sha256 正确")

    with ctx.session_factory() as session:
        rows = session.scalars(select(SaiRecordingPart).where(SaiRecordingPart.upload_id == upload_id)).all()
        c.check(len(rows) == len(parts), f"分片登记行数={len(rows)}（期望 {len(parts)}，无重复登记）")
        if ctx.engine.dialect.name == "postgresql":
            idx = session.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE tablename = 'sai_recording_part' AND indexdef ILIKE '%UNIQUE%'"
                )
            ).fetchall()
            unique = [row[0] for row in idx]
        else:
            idx = session.execute(text("PRAGMA index_list('sai_recording_part')")).fetchall()
            unique = [row[1] for row in idx if row[2] == 1]
        c.check(len(unique) >= 1, f"存在唯一索引: {unique}")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
