"""检查 01：运行环境与依赖版本（并声明本环境无法验证的部分）。"""
from __future__ import annotations

import platform
import sys

from _harness import Check


def main() -> int:
    c = Check("01_check_env")
    c.note(f"python={platform.python_version()} platform={platform.platform()}")
    c.check(sys.version_info >= (3, 11), "Python 版本 >= 3.11")

    for name in ("fastapi", "sqlalchemy", "alembic", "pydantic", "httpx", "pytest"):
        try:
            module = __import__(name)
            version = getattr(module, "__version__", None) or getattr(module, "VERSION", "?")
            c.check(True, f"{name} 可用 version={version}")
        except Exception as exc:  # noqa: BLE001
            c.check(False, f"{name} 不可用: {exc!r}")

    for name, why in (
        ("boto3", "本环境未安装，对象存储用本地目录桩"),
        ("psycopg", "本环境未安装且 PostgreSQL 服务未运行，迁移未在 PG16 实跑"),
    ):
        try:
            __import__(name)
            c.note(f"INFO  {name} 已安装（{why}）")
        except Exception:  # noqa: BLE001
            c.note(f"INFO  {name} 未安装：{why}")

    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
