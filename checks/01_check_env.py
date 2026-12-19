"""检查 01：运行环境、依赖版本与本次使用的后端。"""
from __future__ import annotations

import platform
import sys

from _harness import STORAGE_ENDPOINT, TEST_DATABASE_URL, USE_PG, USE_S3, Check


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

    for name, required in (("boto3", USE_S3), ("psycopg", USE_PG)):
        try:
            module = __import__(name)
            c.check(True, f"{name} 可用 version={getattr(module, '__version__', '?')}")
        except Exception as exc:  # noqa: BLE001
            if required:
                c.check(False, f"{name} 不可用（当前后端需要）: {exc!r}")
            else:
                c.note(f"INFO  {name} 未安装：当前后端不需要")

    driver = TEST_DATABASE_URL.split("://")[0] if TEST_DATABASE_URL else "sqlite"
    c.note(f"INFO  数据库后端={'PostgreSQL' if USE_PG else 'SQLite 文件'} driver={driver}")
    c.note(f"INFO  对象存储后端={'S3 兼容服务 ' + STORAGE_ENDPOINT if USE_S3 else '本地目录桩'}")
    return c.finish()


if __name__ == "__main__":
    sys.exit(main())
