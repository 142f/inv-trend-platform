"""持仓视图读取层：只读 ``outputs/positions/持仓快照_v1.json``（由 application 导出）。

为什么是读文件而不是读台账：``webapi`` 是只读展示适配器，架构契约禁止它 import
``inv_trend.application``。台账 → 快照文件的转换在
``inv_trend.application.positions.export`` 里完成，CLI 用
``inv-trend positions snapshot --write`` 刷新快照，webapi 只读结果。

三种状态必须严格区分：
* ``ok``：快照存在且有持仓；
* ``empty``：快照存在但没有未平仓持仓（不是错误）；
* ``unavailable``：快照文件缺失/损坏——此时不给持仓层面结论，页面显示原因，
  **绝不当成「0 持仓」**。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

__all__ = ["positions_snapshot"]

SCHEMA = "positions_snapshot/v1"


def _empty(reason: str, *, status: str) -> dict:
    return {
        "status": status,
        "reason": reason,
        "positions": [],
        "summary": {"count": 0, "notional": 0.0, "unrealized_pnl": 0.0, "realized_pnl": 0.0},
        "gaps": [reason] if status != "empty" else [],
    }


def positions_snapshot(path: Path | str | None) -> dict:
    """返回 ``{status, reason, positions, summary, gaps}``；任何异常都降级为 unavailable。"""

    if path is None:
        return _empty("未配置持仓快照路径", status="unavailable")
    target = Path(path)
    if not target.is_file():
        return _empty(
            "尚未生成持仓快照：运行 `inv-trend positions snapshot --write` 后这里会显示持仓",
            status="unavailable",
        )
    try:
        payload: Any = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return _empty(f"持仓快照不可读：{exc.__class__.__name__}", status="unavailable")
    if not isinstance(payload, Mapping):
        return _empty("持仓快照结构异常（不是对象）", status="unavailable")

    raw_positions = payload.get("positions")
    if not isinstance(raw_positions, list):
        return _empty("持仓快照结构异常（positions 不是数组）", status="unavailable")
    positions = []
    for item in raw_positions:
        if not isinstance(item, Mapping):
            continue
        positions.append({
            "symbol": str(item.get("symbol") or ""),
            "market": str(item.get("market") or ""),
            "qty": item.get("qty"),
            "avg_price": item.get("avg_price"),
            "last_price": item.get("mark_price"),
            "unrealized_pnl": item.get("unrealized_pnl"),
            "stop": item.get("stop"),
            "opened_at": item.get("opened_at"),
            "position_ref": item.get("position_ref") or item.get("ref"),
        })
    summary = payload.get("summary") or {}
    if not positions:
        return _empty("持仓快照已加载，当前没有未平仓持仓", status="empty")
    return {
        "status": "ok",
        "reason": None,
        "positions": positions,
        "summary": {
            "count": summary.get("count", len(positions)),
            "notional": summary.get("notional"),
            "unrealized_pnl": summary.get("unrealized_pnl"),
            "realized_pnl": summary.get("realized_pnl"),
        },
        "gaps": list(payload.get("gaps") or []),
        "generated_at": payload.get("generated_at"),
        # 净值历史由 application 导出；缺失时 portfolio_view 自行降级，不猜回撤。
        "equity_history": payload.get("equity_history"),
        "equity_peak": payload.get("equity_peak"),
    }