"""平仓复盘统计与 JSON 落盘。"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Mapping

from .ledger import PositionLedger, _parse_datetime

__all__ = ["review", "write_review"]


def review(
    ledger: PositionLedger,
    marks: Mapping[tuple[str, str], float] | Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """汇总已平仓交易。

    ``marks`` 保留为行情输入契约（例如后续用于平仓日 mark-to-market）；当前
    平仓盈亏以台账 ``closed`` 事件中的实际成交价、费用和持有时间为准。
    """
    del marks  # 当前版本不使用单点行情反推历史止损，避免把最新价误当历史路径。

    trades: list[dict[str, Any]] = []
    for event in ledger.events:
        if event.get("type") != "closed":
            continue
        opened_at = _parse_datetime(event.get("opened_at"), field="opened_at")
        closed_at = _parse_datetime(event.get("closed_at"), field="closed_at")
        holding_days = (closed_at - opened_at).total_seconds() / 86400.0
        if event.get("holding_days") is not None:
            # 事件内值保留为审计记录；这里仍以时间戳重算，防止手工字段漂移。
            holding_days = float(event["holding_days"])

        reason = event.get("exit_reason") or event.get("reason") or "UNKNOWN"
        stop_breached = event.get("stop_breached")
        if stop_breached is None:
            normalized = str(reason).upper().replace("-", "_").replace(" ", "_")
            stop_breached = normalized in {
                "STOP_EXIT",
                "STOP_LOSS",
                "STOP",
                "STOP_TRIGGERED",
            }

        pnl = float(event.get("realized_pnl", 0.0))
        trades.append(
            {
                "symbol": event.get("symbol"),
                "market": event.get("market"),
                "position_ref": event.get("position_ref"),
                "qty": float(event.get("qty", 0.0)),
                "avg_price": float(event.get("avg_price", 0.0)),
                "exit_price": float(event.get("price", 0.0)),
                "fees": float(event.get("fees", 0.0)),
                "realized_pnl": pnl,
                "opened_at": opened_at.isoformat(),
                "closed_at": closed_at.isoformat(),
                "holding_days": holding_days,
                "exit_reason": reason,
                "reason": reason,
                "stop_breached": bool(stop_breached),
            }
        )

    closed_count = len(trades)
    wins = [trade for trade in trades if trade["realized_pnl"] > 0]
    losses = [trade for trade in trades if trade["realized_pnl"] < 0]
    average_win = (
        sum(trade["realized_pnl"] for trade in wins) / len(wins)
        if wins
        else None
    )
    average_loss = (
        sum(abs(trade["realized_pnl"]) for trade in losses) / len(losses)
        if losses
        else None
    )
    average_holding_days = (
        sum(trade["holding_days"] for trade in trades) / closed_count
        if closed_count
        else None
    )

    by_exit_reason: dict[str, dict[str, Any]] = {}
    for trade in trades:
        reason = str(trade["exit_reason"])
        bucket = by_exit_reason.setdefault(
            reason,
            {
                "count": 0,
                "wins": 0,
                "losses": 0,
                "realized_pnl": 0.0,
                "win_rate": None,
            },
        )
        bucket["count"] += 1
        bucket["realized_pnl"] += trade["realized_pnl"]
        if trade["realized_pnl"] > 0:
            bucket["wins"] += 1
        elif trade["realized_pnl"] < 0:
            bucket["losses"] += 1
        bucket["win_rate"] = bucket["wins"] / bucket["count"]

    summary = {
        "closed_count": closed_count,
        "win_count": len(wins),
        "loss_count": len(losses),
        "flat_count": closed_count - len(wins) - len(losses),
        "win_rate": len(wins) / closed_count if closed_count else None,
        "average_win": average_win,
        "average_loss": average_loss,
        "profit_loss_ratio": (
            average_win / average_loss
            if average_win is not None and average_loss not in (None, 0.0)
            else None
        ),
        "average_holding_days": average_holding_days,
        "by_exit_reason": by_exit_reason,
    }

    review_date = datetime.now().astimezone().date().isoformat()

    return {
        "schema_version": "positions_review_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "review_date": review_date,
        "trade_count": closed_count,
        "trades": trades,
        "summary": summary,
    }


def write_review(directory: str | Path, report: Mapping[str, Any]) -> Path:
    """原子写入 ``<directory>/复盘/复盘_YYYY-MM-DD.json``。"""
    target_dir = Path(directory)
    if target_dir.name != "复盘":
        target_dir = target_dir / "复盘"
    target_dir.mkdir(parents=True, exist_ok=True)

    review_date = report.get("review_date")
    if not review_date:
        generated_at = report.get("generated_at")
        if isinstance(generated_at, datetime):
            review_date = generated_at.date().isoformat()
        elif generated_at:
            review_date = _parse_datetime(generated_at, field="generated_at").date().isoformat()
        else:
            review_date = datetime.now().astimezone().date().isoformat()

    path = target_dir / f"复盘_{review_date}.json"
    payload = dict(report)
    payload.setdefault("review_date", review_date)

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=target_dir,
    )
    temporary_path = Path(temporary_name)
    try:
        with open(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        Path.replace(temporary_path, path)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise
    return path
