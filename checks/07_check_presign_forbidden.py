"""检查 07：第四人（非上传人/主管/审计）请求下载返 403 且响应不含预签名字段。"""
from __future__ import annotations

import sys

from _harness import AUDITOR, STRANGER, SUPERVISOR, UPLOADER, Check, auth, build, new_workspace, post_chunk, wav_bytes


def main() -> int:
    c = Check("07_check_presign_forbidden")
    ws = new_workspace("forbidden")
    ctx = build(ws)
    rec_id = post_chunk(ctx.client, data=wav_bytes(), filename="visit.wav",
                        chunk_index=0, total_chunks=1, duration_sec=60).json()["recording_id"]

    resp = ctx.client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(STRANGER))
    c.note(f"第四人 HTTP {resp.status_code} body={resp.text}")
    c.check(resp.status_code == 403, "第四人返回 403")
    body = resp.json()
    c.check("url" not in body and "expires_at" not in body and "token" not in resp.text,
            "响应不含任何预签名字段")

    for user_id in (UPLOADER, SUPERVISOR, AUDITOR):
        ok = ctx.client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(user_id))
        c.check(ok.status_code == 200, f"{user_id} 返回 {ok.status_code}（允许下载）")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
