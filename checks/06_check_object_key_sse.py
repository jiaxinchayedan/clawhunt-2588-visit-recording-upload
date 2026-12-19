"""检查 06：对象键不含人名/企业名、桶禁公开读、服务端加密。"""
from __future__ import annotations

import json
import re
import sys
import uuid

from _harness import (
    BUCKET,
    ORG,
    SITE,
    STORAGE_ENDPOINT,
    USE_S3,
    VISIT,
    Check,
    build,
    fetch_presigned,
    new_workspace,
    post_chunk,
    s3_client,
    wav_bytes,
)

from app.storage import BucketPublicReadForbidden, LocalPrivateBucket, S3PrivateBucket
import os


def main() -> int:
    c = Check("06_check_object_key_sse")
    ws = new_workspace("objkey")
    ctx = build(ws)
    resp = post_chunk(ctx.client, data=wav_bytes(), filename="张三-某某公司-拜访.wav",
                      chunk_index=0, total_chunks=1, duration_sec=60)
    key = resp.json()["object_key"]
    c.note(f"object_key={key}")
    c.check(re.fullmatch(rf"{ORG}/{SITE}/{VISIT}/[0-9a-f-]{{36}}", key) is not None, "对象键为 org/site/visit/uuid")
    c.check("张三" not in key and "某某公司" not in key, "对象键不含人名或企业名")

    if USE_S3:
        meta = ctx.bucket.head(key)
        c.check(meta is not None and meta.sse == "AES256", f"存储服务回报对象加密方式 sse={meta.sse if meta else None}")
        unsigned = fetch_presigned(ctx.client, f"{STORAGE_ENDPOINT.rstrip('/')}/{BUCKET}/{key}")
        c.check(unsigned.status_code == 403, f"不带签名的直连请求 HTTP {unsigned.status_code}（桶非公开读）")
    else:
        meta_path = ws / "storage" / BUCKET / (key + ".meta.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        c.note(f"object meta={meta}")
        c.check(meta["sse"] == "AES256", "对象带服务端加密标记 sse=AES256（本地桩只写标记，不做真加密）")

    try:
        LocalPrivateBucket(root=ws / "storage", bucket=BUCKET, public_read=True)
        c.check(False, "公开读桶应被拒绝")
    except BucketPublicReadForbidden as exc:
        c.check(True, f"公开读桶被拒绝: {exc}")

    if USE_S3:
        admin = s3_client()
        name = f"check-public-{uuid.uuid4().hex[:8]}"
        admin.create_bucket(Bucket=name)
        try:
            admin.put_bucket_policy(
                Bucket=name,
                Policy=json.dumps(
                    {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Principal": "*",
                                "Action": ["s3:GetObject"],
                                "Resource": [f"arn:aws:s3:::{name}/*"],
                            }
                        ],
                    }
                ),
            )
            try:
                S3PrivateBucket(
                    endpoint=STORAGE_ENDPOINT,
                    access_key=os.environ["SAI_TEST_STORAGE_ACCESS_KEY"],
                    secret_key=os.environ["SAI_TEST_STORAGE_SECRET_KEY"],
                    bucket=name,
                    region=ctx.settings.storage_region,
                    sse=ctx.settings.storage_sse,
                )
                c.check(False, "策略放开公开读的桶应被拒绝")
            except BucketPublicReadForbidden as exc:
                c.check(True, f"策略放开公开读的桶被拒绝: {exc}")
        finally:
            admin.delete_bucket_policy(Bucket=name)
            admin.delete_bucket(Bucket=name)
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
