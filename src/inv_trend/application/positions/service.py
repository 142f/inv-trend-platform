"""持仓事实到监控状态机、账户快照的应用服务。

``facts_for`` 严格区分三种状态：
- ``True``：台账中有当前持仓；
- ``False``：台账已存在且确认无持仓；
- ``None``：没有台账、市场歧义或事实未知，不允许状态机猜测。
"""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path
from typing import Any, Mapping

from inv_trend.core.监控模型_v1 import StateRecord
from inv_trend.monitoring.状态机 import Facts, Transition, transition

from .ledger import Position, PositionLedger

__all__ = [
    "DEFAULT_LEDGER_PATH",
    "PositionService",
    "account_snapshot",
    "apply_to_state",
    "facts_for",
]

DEFAULT_LEDGER_PATH = Path("outputs") / "持仓台账_v1.jsonl"


class PositionService:
    def __init__(self, ledger: PositionLedger | str | Path | None = None) -> None:
        if ledger is None:
            ledger = PositionLedger(DEFAULT_LEDGER_PATH)
        elif isinstance(ledger, (str, Path)):
            ledger = PositionLedger(ledger)
        self.ledger = ledger

    def facts_for(self, symbol: str, market: str | None = None) -> dict[str, Any]:
        """返回状态机所需的持仓事实；未知时三个字段均为 ``None``。"""
        if not self.ledger.path.exists():
            return {
                "position_open": None,
                "position_ref": None,
                "position_direction": None,
            }

        positions = self.ledger.replay()
        if market is not None:
            key = (symbol.upper(), market.upper())
            position = positions.get(key)
            if position is None:
                return {
                    "position_open": False,
                    "position_ref": None,
                    "position_direction": None,
                }
            return self._open_facts(position, self.ledger.position_ref_for(*key))

        matches = [
            (key, position)
            for key, position in positions.items()
            if key[0] == symbol.upper()
        ]
        if len(matches) == 1:
            key, position = matches[0]
            return self._open_facts(position, self.ledger.position_ref_for(*key))
        if len(matches) == 0:
            return {
                "position_open": False,
                "position_ref": None,
                "position_direction": None,
            }

        # 同一 symbol 跨市场存在多个持仓，不能把其中一个当成全局事实。
        return {
            "position_open": None,
            "position_ref": None,
            "position_direction": None,
        }

    @staticmethod
    def _open_facts(position: Position, position_ref: str | None) -> dict[str, Any]:
        return {
            "position_open": True,
            "position_ref": position_ref,
            "position_direction": position.direction,
        }

    def account_snapshot(
        self,
        marks: Mapping[tuple[str, str], float] | Mapping[str, float] | None = None,
    ) -> dict[str, Any]:
        """账户级汇总。

        缺少某个标的的最新价时，名义金额和未实现盈亏暂以持仓成本价估值，
        并在 ``missing_marks`` 中显式列出，避免把缺失行情伪装成真实市价。
        """
        mark_map = marks or {}
        positions = self.ledger.replay()
        notional = 0.0
        unrealized_pnl = 0.0
        realized_pnl = 0.0
        fees_paid = 0.0
        missing_marks: list[str] = []
        position_rows: list[dict[str, Any]] = []

        for (symbol, market), position in sorted(positions.items()):
            mark = _lookup_mark(mark_map, symbol, market)
            if mark is None:
                mark = position.avg_price
                missing_marks.append(f"{symbol}:{market}")
            else:
                mark = float(mark)

            position_notional = abs(position.qty * mark)
            position_unrealized = (
                position.direction
                * position.qty
                * (mark - position.avg_price)
            )
            notional += position_notional
            unrealized_pnl += position_unrealized
            realized_pnl += position.realized_pnl
            fees_paid += position.fees_paid
            position_rows.append(
                {
                    "symbol": symbol,
                    "market": market,
                    "qty": position.qty,
                    "avg_price": position.avg_price,
                    "mark_price": mark,
                    "notional": position_notional,
                    "unrealized_pnl": position_unrealized,
                    "realized_pnl": position.realized_pnl,
                    "fees_paid": position.fees_paid,
                    "direction": position.direction,
                    "opened_at": position.opened_at.isoformat(),
                }
            )

        return {
            "position_count": len(positions),
            "notional": notional,
            "unrealized_pnl": unrealized_pnl,
            "realized_pnl": realized_pnl,
            "fees_paid": fees_paid,
            "missing_marks": missing_marks,
            "positions": position_rows,
        }


def _lookup_mark(
    marks: Mapping[Any, float],
    symbol: str,
    market: str,
) -> float | None:
    exact = marks.get((symbol, market))
    if exact is not None:
        return float(exact)
    symbol_only = marks.get(symbol)
    if symbol_only is not None:
        return float(symbol_only)
    upper_symbol = symbol.upper()
    for key, value in marks.items():
        if isinstance(key, tuple) and key[0].upper() == upper_symbol and key[1].upper() == market.upper():
            return float(value)
        if isinstance(key, str) and key.upper() == upper_symbol:
            return float(value)
    return None


def apply_to_state(
    record: StateRecord,
    facts_dict: Mapping[str, Any],
) -> Transition:
    """把台账事实包成 ``Facts`` 并调用既有状态机。

    这里不修改 ``record``；是否进入 ``Phase.EXIT`` 仍完全由状态机规则决定。
    """
    allowed_fields = {field.name for field in fields(Facts)}
    values: dict[str, Any] = {
        "setup": False,
        "candidate": False,
        "close_confirmed": False,
        "trend_allowed": True,
        "execution_allowed": True,
        "quality_allowed": True,
        "fresh": True,
        "direction": record.direction,
        "exit_triggered": False,
        "exit_code": "TREND_EXIT",
        "position_open": None,
        "position_ref": None,
        "position_direction": None,
    }
    for key, value in facts_dict.items():
        if key in allowed_fields:
            values[key] = value

    if (
        values["position_open"] is True
        and values["position_direction"] is None
        and record.direction != 0
    ):
        values["position_direction"] = record.direction

    facts = Facts(**values)
    return transition(record, facts)


def facts_for(
    symbol: str | PositionLedger,
    market: str | None = None,
    ledger: PositionLedger | str | Path | None = None,
) -> dict[str, Any]:
    """模块级便捷入口；支持 ``facts_for(symbol)`` 与 ``facts_for(ledger, symbol)``。"""
    if isinstance(symbol, PositionLedger):
        explicit_ledger = symbol
        explicit_symbol = market
        explicit_market = ledger if isinstance(ledger, str) else None
        return PositionService(explicit_ledger).facts_for(
            explicit_symbol,
            explicit_market,
        )
    return PositionService(ledger).facts_for(symbol, market)


def account_snapshot(
    ledger: PositionLedger | str | Path,
    marks: Mapping[tuple[str, str], float] | Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """模块级账户汇总入口。"""
    return PositionService(ledger).account_snapshot(marks)
