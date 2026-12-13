"""依次运行全部 11 个检查脚本，汇总结果。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

CHECKS = sorted(p for p in Path(__file__).resolve().parent.glob("[0-9][0-9]_check_*.py"))


def main() -> int:
    failed = []
    for script in CHECKS:
        print("")
        print(">>> " + script.name, flush=True)
        proc = subprocess.run([sys.executable, "-u", str(script)], cwd=str(script.parent))
        if proc.returncode != 0:
            failed.append(script.name)
    print("")
    print(f"共 {len(CHECKS)} 个检查脚本，失败 {len(failed)} 个：{failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
