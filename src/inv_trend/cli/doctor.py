"""Environment self-check for inv-trend-platform.

Checks the interpreter version, required/optional dependencies, and the
presence of the data, config and deliverables directories.  The command never
writes to disk and never opens market data.
"""

from __future__ import annotations

import argparse
import importlib.util
import platform
import sys
from pathlib import Path

from inv_trend import __version__

# (导入模块名, 是否必需, 用途)
_DEPENDENCIES: tuple[tuple[str, bool, str], ...] = (
    ("numpy", True, "数值计算"),
    ("pandas", True, "行情与特征计算"),
    ("pyarrow", True, "Parquet 行情读写"),
    ("yaml", True, "YAML 配置解析"),
    ("duckdb", True, "历史行情查询引擎"),
    ("rich", True, "终端表格与报告输出"),
    ("openpyxl", True, "Excel 成分股/财务快照读取"),
    ("fastapi", False, "监控只读看板（monitoring 可选组）"),
    ("uvicorn", False, "监控只读看板服务（monitoring 可选组）"),
    ("okx", False, "OKX 数据源（okx 可选组）"),
    ("websockets", False, "OKX 实时订阅（okx 可选组）"),
    ("dotenv", False, "OKX 凭据加载（okx 可选组）"),
    ("MetaTrader5", False, "MT5 数据源（mt5 可选组，仅 Windows）"),
)


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def run_checks(root: str | Path | None = None) -> list[tuple[str, str, str]]:
    """Return ``[(level, item, detail)]`` where level is PASS/WARN/FAIL."""

    base = Path(root) if root is not None else Path.cwd()
    checks: list[tuple[str, str, str]] = []

    py_ok = sys.version_info >= (3, 10)
    checks.append(
        (
            "PASS" if py_ok else "FAIL",
            "Python 版本",
            f"{platform.python_version()}（需要 >= 3.10）",
        )
    )

    for module, required, purpose in _DEPENDENCIES:
        if _has_module(module):
            checks.append(("PASS", f"依赖 {module}", purpose))
        else:
            level = "FAIL" if required else "WARN"
            checks.append((level, f"依赖 {module}", f"未安装（{purpose}）"))

    for label, folder, hint in (
        ("行情数据目录", "data", "缺少时研究/回测前需要先准备本地行情"),
        ("配置文件目录", "config", "缺少时部分策略配置将回退到包内默认值"),
        ("展示产物目录", "deliverables", "缺少时固定展示页只能预览包内静态页面"),
    ):
        path = base / folder
        if path.is_dir():
            checks.append(("PASS", label, str(path)))
        else:
            checks.append(("WARN", label, f"未找到 {path}（{hint}）"))

    checks.append(("PASS", "项目版本", f"inv-trend-platform {__version__}"))
    return checks


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="inv-trend doctor",
        description="inv-trend-platform 环境自检：Python、依赖与常用目录",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path.cwd(),
        help="仓库根目录（默认当前工作目录）",
    )
    args = parser.parse_args(argv)

    checks = run_checks(args.root)
    for level, item, detail in checks:
        print(f"[{level}] {item}: {detail}")
    failures = sum(1 for level, _, _ in checks if level == "FAIL")
    warnings = sum(1 for level, _, _ in checks if level == "WARN")
    print(f"自检完成：{len(checks)} 项，FAIL {failures}，WARN {warnings}")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())