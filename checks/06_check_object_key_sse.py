"""检查 06：对象键不含人名/企业名、桶禁公开读、服务端加密标记。"""
from __future__ import annotations

import json
import re
import sys

from _harness import BUCKET, ORG, SITE, VISIT, Check, build, new_workspace, post_chunk, wav_bytes

from app.storage import BucketPublicReadForbidden, LocalPrivateBucket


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

    meta_path = ws / "storage" / BUCKET / (key + ".meta.json")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    c.note(f"object meta={meta}")
    c.check(meta["sse"] == "AES256", "对象带服务端加密标记 sse=AES256（本地桩只写标记，不做真加密）")

    try:
        LocalPrivateBucket(root=ws / "storage", bucket=BUCKET, public_read=True)
        c.check(False, "公开读桶应被拒绝")
    except BucketPublicReadForbidden as exc:
        c.check(True, f"公开读桶被拒绝: {exc}")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
