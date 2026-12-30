"""把持仓台账导出为只读快照 JSON，供 webapi/页面读取（保持 webapi 不依赖 application）。

分层理由：``webapi`` 是只读展示适配器，只允许读文件。台账在 ``application`` 里，
因此由本模块（application 层）把"台账 → 文件"这一步做完，webapi 只读结果文件，
无需 import application，架构契约（tests/test_architecture_boundaries.py）不被破坏。

产物结构（``持仓快照_v1``）：

.. code-block:: json

    {
      "schema": "positions_snapshot/v1",
      "generated_at": "2026-12-27T02:00:00+00:00",
      "status": "ok" | "empty",
      "positions": [{"symbol", "market", "qty", "avg_price", "mark_price", ...}],
      "summary": {"count", "notional", "unrealized_pnl", "realized_pnl"},
      "gaps": ["缺少最新价，按成本价估值：600519:A"]
    }
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .service import account_snapshot

SCHEMA = "positions_snapshot/v1"


def build_snapshot(ledger_path: str | Path, marks: Mapping[Any, float] | None = None) -> dict:
    """读取台账并生成快照字典（不含写入）。台账不存在时返回 ``empty`` 而不是报错。"""

    path = Path(ledger_path)
    if not path.is_file():
        return {
            "schema": SCHEMA,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "status": "empty",
            "positions": [],
            "summary": {"count": 0, "notional": 0.0, "unrealized_pnl": 0.0, "realized_pnl": 0.0},
            "gaps": ["尚未登记任何持仓（台账文件不存在）"],
        }
    snapshot = account_snapshot(path, marks or {})
    positions = list(snapshot.get("positions") or [])
    gaps = []
    if snapshot.get("missing_marks"):
        gaps.append("缺少最新价，按成本价估值：" + "、".join(snapshot["missing_marks"]))
    return {
        "schema": SCHEMA,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "status": "ok" if positions else "empty",
        "positions": positions,
        "summary": {
            "count": snapshot.get("position_count", len(positions)),
            "notional": round(float(snapshot.get("notional") or 0.0), 2),
            "unrealized_pnl": round(float(snapshot.get("unrealized_pnl") or 0.0), 2),
            "realized_pnl": round(float(snapshot.get("realized_pnl") or 0.0), 2),
        },
        "gaps": gaps,
    }


def write_snapshot(path: str | Path, snapshot: dict) -> Path:
    """原子写：先写同目录临时文件再 ``os.replace``，避免读到半截 JSON。"""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_suffix(target.suffix + ".staging")
    staged.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(staged, target)
    return target