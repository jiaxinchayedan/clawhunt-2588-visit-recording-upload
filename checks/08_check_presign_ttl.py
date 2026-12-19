"""检查 08：上传人/主管/审计均返 200，且 URL 过期时间与当前时间差在 590–610 秒。"""
from __future__ import annotations

import sys
from datetime import datetime, timezone

from _harness import (
    AUDITOR,
    SUPERVISOR,
    UPLOADER,
    USE_S3,
    Check,
    auth,
    build,
    fetch_presigned,
    new_workspace,
    post_chunk,
    wav_bytes,
)


def main() -> int:
    c = Check("08_check_presign_ttl")
    ws = new_workspace("ttl")
    ctx = build(ws)
    rec_id = post_chunk(ctx.client, data=wav_bytes(), filename="visit.wav",
                        chunk_index=0, total_chunks=1, duration_sec=60).json()["recording_id"]

    for user_id in (UPLOADER, SUPERVISOR, AUDITOR):
        resp = ctx.client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(user_id))
        c.check(resp.status_code == 200, f"{user_id} HTTP {resp.status_code}")
        body = resp.json()
        delta = (datetime.fromisoformat(body["expires_at"]) - datetime.now(timezone.utc)).total_seconds()
        expected_issuer = "storage" if USE_S3 else "api"
        c.note(f"{user_id} expires_in={body['expires_in']} delta={delta:.2f}s issued_by={body['issued_by']}")
        c.check(590 <= delta <= 610, f"{user_id} 过期时间差 {delta:.2f}s 在 590–610 秒内")
        c.check(body["issued_by"] == expected_issuer, f"{user_id} 链接签发方={body['issued_by']}（期望 {expected_issuer}）")

    url = ctx.client.get(f"/api/sai/recordings/{rec_id}/download-url", headers=auth(UPLOADER)).json()["url"]
    data = fetch_presigned(ctx.client, url)
    c.check(data.status_code == 200 and data.content == wav_bytes(), "预签名 URL 可取回对象")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
