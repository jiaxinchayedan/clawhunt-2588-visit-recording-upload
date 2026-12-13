"""检查 03：伪装文件（txt 改名 mp3）上传返 415，且该拜访记录数为 0。"""
from __future__ import annotations

import sys

from _harness import TXT_CONTENT, UPLOADER, VISIT, Check, auth, build, new_workspace, post_chunk

from sqlalchemy import func, select

from app.models import SaiRecording


def main() -> int:
    c = Check("03_check_upload_fake_415")
    ws = new_workspace("fake")
    ctx = build(ws)
    resp = post_chunk(
        ctx.client,
        data=TXT_CONTENT,
        filename="fake.mp3",
        chunk_index=0,
        total_chunks=1,
        duration_sec=60,
    )
    c.note(f"HTTP {resp.status_code} body={resp.text}")
    c.check(resp.status_code == 415, "伪装文件返回 415")

    with ctx.session_factory() as session:
        count = session.scalar(
            select(func.count()).select_from(SaiRecording).where(SaiRecording.visit_id == VISIT)
        )
    c.check(count == 0, f"该拜访录音记录数 = {count}（期望 0）")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
