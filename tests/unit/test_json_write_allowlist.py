"""Freeze direct Path.write_text(json.dumps(...)) call sites.

These publishers keep different dump options, so they are not folded into one
helper. A new call site has to be added here on purpose.
"""

from __future__ import annotations

import ast
from pathlib import Path


DIRECT_JSON_WRITE_TEXT = {
    "adapters/multi_asset/data/exporter.py": 1,
    "adapters/multi_asset/us_trend_alerts.py": 1,
    "application/backtest/core_dataset_runner.py": 1,
    "application/backtest/panel_strategy.py": 1,
    "application/backtest/single_artifacts.py": 1,
    "application/daily/refresh_pipeline.py": 1,
    "application/manifest.py": 1,
    "application/market_panels/市场聚合.py": 1,
    "application/perpetual_audit/候选比较.py": 1,
    "application/perpetual_audit/审计服务.py": 1,
    "data/fundamentals.py": 1,
    "data/snapshot.py": 1,
    "data/us_extras.py": 1,
    "data/永续历史.py": 1,
}


def _dumps_inside(node: ast.AST) -> bool:
    for child in ast.walk(node):
        func = getattr(child, "func", None)
        if isinstance(func, ast.Attribute) and func.attr == "dumps":
            return True
    return False


def test_direct_json_write_text_sites_match_the_frozen_allowlist() -> None:
    root = Path(__file__).resolve().parents[2] / "src" / "inv_trend"
    counts: dict[str, int] = {}
    for path in root.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found = 0
        for node in ast.walk(tree):
            func = getattr(node, "func", None)
            if isinstance(func, ast.Attribute) and func.attr == "write_text" and _dumps_inside(node):
                found += 1
        if found:
            counts[path.relative_to(root).as_posix()] = found
    assert counts == DIRECT_JSON_WRITE_TEXT
