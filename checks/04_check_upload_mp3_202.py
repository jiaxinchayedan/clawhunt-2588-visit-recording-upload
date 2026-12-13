"""检查 04：真实 mp3 上传返 202，且该拜访记录数为 1。"""
from __future__ import annotations

import hashlib
import re
import sys

from _harness import ORG, SITE, UPLOADER, VISIT, Check, build, mp3_bytes, new_workspace, post_chunk

from sqlalchemy import func, select

from app.models import RecordingStatus, SaiRecording


def main() -> int:
    c = Check("04_check_upload_mp3_202")
    ws = new_workspace("mp3")
    ctx = build(ws)
    data = mp3_bytes()
    resp = post_chunk(ctx.client, data=data, filename="visit.mp3", chunk_index=0, total_chunks=1, duration_sec=120)
    c.note(f"HTTP {resp.status_code} body={resp.text}")
    c.check(resp.status_code == 202, "真实 mp3 返回 202")

    body = resp.json()
    c.check(body["completed"] is True, "completed=true")
    c.check(body["format"] == "mp3", f"format={body['format']}")
    c.check(body["sha256"] == hashlib.sha256(data).hexdigest(), "sha256 与内容一致")
    c.check(re.fullmatch(rf"{ORG}/{SITE}/{VISIT}/[0-9a-f-]{{36}}", body["object_key"]) is not None,
            f"object_key={body['object_key']}")

    with ctx.session_factory() as session:
        count = session.scalar(
            select(func.count()).select_from(SaiRecording).where(SaiRecording.visit_id == VISIT)
        )
        rec = session.scalars(select(SaiRecording)).one()
        c.check(count == 1, f"该拜访录音记录数 = {count}（期望 1）")
        c.check(rec.status is RecordingStatus.uploaded, f"status={rec.status.value}")
        c.check(rec.uploader_id == UPLOADER, f"uploader_id={rec.uploader_id}")
        c.check(rec.supervisor_id is not None, f"supervisor_id={rec.supervisor_id}")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
