"""检查 12：预签名密钥只从环境变量读取；未设置时启动即报错，代码里没有默认密钥。"""
from __future__ import annotations

import os
import subprocess
import sys

from _harness import REPO, Check

APP_FILES = sorted((REPO / "app").rglob("*.py"))


def _run(code: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def main() -> int:
    c = Check("12_check_presign_secret")
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SAI_")}
    clean["PYTHONIOENCODING"] = "utf-8"

    proc = _run("import app.config as m; m.load_settings()", clean)
    tail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
    c.note(f"未设置 SAI_PRESIGN_SECRET：exit={proc.returncode} 报错={tail}")
    c.check(proc.returncode != 0, "未设置密钥时 load_settings 报错退出")
    c.check("SAI_PRESIGN_SECRET" in proc.stderr, "报错信息点名 SAI_PRESIGN_SECRET")

    proc = _run("from app.main import create_app; create_app()", clean)
    c.check(proc.returncode != 0, f"未设置密钥时应用启动失败（exit={proc.returncode}）")

    proc = _run(
        "import app.config as m; s = m.load_settings(); print('ok', len(s.presign_secret))",
        {**clean, "SAI_PRESIGN_SECRET": "check-only-secret-value"},
    )
    c.check(proc.returncode == 0 and proc.stdout.startswith("ok"), f"设置密钥后正常加载：{proc.stdout.strip()}")

    hits = [
        str(path.relative_to(REPO))
        for path in APP_FILES
        if "DEV_PRESIGN_SECRET" in path.read_text(encoding="utf-8")
        or "dev-only-insecure" in path.read_text(encoding="utf-8")
    ]
    c.check(not hits, f"app/ 下没有默认密钥常量：{hits}")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
