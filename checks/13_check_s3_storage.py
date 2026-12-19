"""检查 13：在真实 S3 兼容服务上实跑上传、下载与清理。

需要设置 SAI_TEST_STORAGE_ENDPOINT / SAI_TEST_STORAGE_ACCESS_KEY / SAI_TEST_STORAGE_SECRET_KEY；
未设置时本检查记为 SKIP（不伪造通过），需在有 S3 兼容服务的环境里补跑。
"""
from __future__ import annotations

import hashlib
import sys
import time
import uuid
from urllib.parse import parse_qs, urlparse

from _harness import (
    BUCKET,
    EVIDENCE,
    STORAGE_ENDPOINT,
    UPLOADER,
    USE_S3,
    Check,
    auth,
    build,
    days,
    fetch_presigned,
    new_workspace,
    post_chunk,
    run_cleanup_process,
    wav_bytes,
)

from sqlalchemy import select

from app.models import CleanupLog, RecordingStatus, SaiRecording

MARKER = b"SAI-2588-SSE-MARKER-" * 64


def main() -> int:
    if not USE_S3:
        lines = [
            "== 13_check_s3_storage ==",
            "SKIP  未设置 SAI_TEST_STORAGE_ENDPOINT：本检查需要在真实 S3 兼容服务上运行",
            "RESULT 13_check_s3_storage: SKIP",
        ]
        print("\n".join(lines))
        EVIDENCE.mkdir(parents=True, exist_ok=True)
        (EVIDENCE / "13_check_s3_storage.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 0

    c = Check("13_check_s3_storage")
    ws = new_workspace("s3")
    ctx = build(ws)
    c.note(f"endpoint={STORAGE_ENDPOINT} bucket={BUCKET} sse={ctx.settings.storage_sse}")

    # 1) 分片上传：3 片，首片重发一次验证断点续传
    data = wav_bytes(MARKER)
    parts = [data[i : i + 512] for i in range(0, len(data), 512)]
    first = post_chunk(ctx.client, data=parts[0], filename="visit.wav", chunk_index=0,
                       total_chunks=len(parts), duration_sec=120)
    c.check(first.status_code == 200, f"首片 HTTP {first.status_code}（未到齐）")
    upload_id = first.json()["upload_id"]
    again = post_chunk(ctx.client, data=parts[0], filename="visit.wav", chunk_index=0,
                       total_chunks=len(parts), duration_sec=120, upload_id=upload_id)
    c.check(again.status_code == 200 and again.json()["chunk_written"] is False, "重发首片被识别为重传")
    last = None
    for index in range(1, len(parts)):
        last = post_chunk(ctx.client, data=parts[index], filename="visit.wav", chunk_index=index,
                          total_chunks=len(parts), duration_sec=120, upload_id=upload_id)
    c.check(last.status_code == 202, f"末片 HTTP {last.status_code}")
    body = last.json()
    key = body["object_key"]
    c.check(body["sha256"] == hashlib.sha256(data).hexdigest(), "合并后 sha256 与上传内容一致")

    # 2) 服务端加密：存储服务回报的加密方式
    meta = ctx.bucket.head(key)
    c.check(meta is not None and meta.sse == "AES256", f"存储服务回报对象加密方式 sse={meta.sse if meta else None}")

    # 3) 下载链接由存储服务签发，10 分钟有效
    resp = ctx.client.get(f"/api/sai/recordings/{body['recording_id']}/download-url", headers=auth(UPLOADER))
    c.check(resp.status_code == 200, f"上传人请求下载链接 HTTP {resp.status_code}")
    link = resp.json()
    parsed = urlparse(link["url"])
    query = parse_qs(parsed.query)
    c.check(link["issued_by"] == "storage", f"issued_by={link['issued_by']}")
    c.check(link["expires_in"] == 600 and query.get("X-Amz-Expires") == ["600"],
            f"有效期 expires_in={link['expires_in']} X-Amz-Expires={query.get('X-Amz-Expires')}")
    c.check(parsed.netloc == urlparse(STORAGE_ENDPOINT).netloc and "X-Amz-Signature" in query,
            "链接指向存储服务并带签名")
    got = fetch_presigned(ctx.client, link["url"])
    c.check(got.status_code == 200 and got.content == data,
            f"凭预签名链接取回对象 HTTP {got.status_code}，字节一致={got.content == data}")

    # 4) 签名被篡改：存储服务拒绝
    signature = query["X-Amz-Signature"][0]
    tampered = link["url"].replace(signature, ("0" if signature[0] != "0" else "1") + signature[1:])
    bad = fetch_presigned(ctx.client, tampered)
    c.check(bad.status_code == 403, f"篡改签名后 HTTP {bad.status_code}")

    # 5) 过期：存储服务按有效期拒绝
    short = ctx.bucket.presign_get(key, ttl_seconds=1)
    fresh = fetch_presigned(ctx.client, short.url)
    time.sleep(2.5)
    expired = fetch_presigned(ctx.client, short.url)
    c.check(fresh.status_code == 200 and expired.status_code == 403,
            f"1 秒有效期的链接：立即取 HTTP {fresh.status_code}，2.5 秒后 HTTP {expired.status_code}")

    # 6) 桶非公开读
    unsigned = fetch_presigned(ctx.client, f"{STORAGE_ENDPOINT.rstrip('/')}/{BUCKET}/{key}")
    c.check(unsigned.status_code == 403, f"不带签名的直连请求 HTTP {unsigned.status_code}")

    # 7) 保留期清理：置为已到期后跑清理任务子进程
    with ctx.session_factory() as session:
        rec = session.get(SaiRecording, uuid.UUID(body["recording_id"]))
        rec.status = RecordingStatus.transcribed
        rec.retention_until = days(-1)
        session.commit()
    proc = run_cleanup_process(ws)
    c.note("--- 清理任务子进程 stderr ---")
    c.note(proc.stderr.strip())
    c.check(proc.returncode == 0, f"清理任务退出码 = {proc.returncode}（期望 0）")
    with ctx.session_factory() as session:
        rec = session.get(SaiRecording, uuid.UUID(body["recording_id"]))
        c.check(rec.status is RecordingStatus.deleted, f"清理后 status={rec.status.value}")
        rows = session.scalars(select(CleanupLog)).all()
        c.check(len(rows) == 1 and rows[0].result == "ok" and rows[0].deleted_at is not None,
                f"cleanup_log 行数={len(rows)} result={[r.result for r in rows]}")
    c.check(ctx.bucket.head(key) is None, "对象已从存储服务删除")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
