"""检查 11：导出 openapi.json 并校验关键路径与响应码。"""
from __future__ import annotations

import json
import sys

from _harness import REPO, Check, build, new_workspace


def main() -> int:
    c = Check("11_check_openapi")
    ws = new_workspace("openapi")
    ctx = build(ws)
    spec = ctx.app.openapi()
    out = REPO / "openapi.json"
    out.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    c.note(f"openapi.json 已导出：{out}")

    paths = spec["paths"]
    upload = "/api/sai/visits/{visit_id}/recordings"
    c.check(upload in paths, f"存在上传路径 {upload}")
    c.check("post" in paths[upload], "上传路径为 POST")
    codes = set(paths[upload]["post"]["responses"])
    c.check({"200", "202", "415"} <= codes, f"上传响应码声明: {sorted(codes)}")

    dl = "/api/sai/recordings/{recording_id}/download-url"
    c.check(dl in paths and "get" in paths[dl], f"存在预签名路径 {dl}")
    c.check("403" in paths[dl]["get"]["responses"], "预签名路径声明 403")

    c.check("/api/sai/recordings/{recording_id}/transcribing" in paths, "存在 transcribing 状态推进路径")
    c.check("/healthz" in paths, "存在 /healthz")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
