"""Reference reading for the ChiNext / CSI Dividend ratio.

Reads two index close series already present in a market snapshot.
Does not place orders and does not alter any other strategy.
"""

from __future__ import annotations

from typing import Any, Mapping

from inv_trend.core.创业板红利比_v1 import MA_WINDOW, STRATEGY_ID, STATUS, report

GROWTH_SYMBOL = "SZ399006"
DIVIDEND_SYMBOL = "SH000922"
GROWTH_KEY = ("A", GROWTH_SYMBOL)
DIVIDEND_KEY = ("A", DIVIDEND_SYMBOL)


def reading_from_bars(bars_by_key: Mapping[tuple[str, str], Any]) -> dict[str, Any]:
    """One reference record. Missing series stay unavailable instead of being filled."""

    growth = _closes(bars_by_key.get(GROWTH_KEY))
    dividend = _closes(bars_by_key.get(DIVIDEND_KEY))
    days = sorted(set(growth) & set(dividend))
    if not days:
        return _unavailable("这份快照没有创业板指 SZ399006 或中证红利 SH000922 的日线，比值未计算。")
    if len(days) < MA_WINDOW:
        # 交集太短时核心口径会拒绝计算（需要 >=20 个共同交易日）；
        # 适配层必须降级为 UNAVAILABLE，而不是让 ValueError 穿透成 HTTP 500。
        return _unavailable(
            f"两支指数只有 {len(days)} 个共同交易日，不足 {MA_WINDOW} 日，比值暂不计算。"
        )
    try:
        result = report([growth[day] for day in days], [dividend[day] for day in days])
    except ValueError as exc:  # 非有限/非正收盘等脏数据同样降级
        return _unavailable(f"比值计算被拒绝：{exc}")
    return {
        "strategy_id": result.strategy_id,
        "status": result.status,
        "action": result.action,
        "ratio": result.ratio,
        "percentile": result.percentile,
        "growth_weight": result.growth_weight,
        "sample_size": len(days),
        "as_of": days[-1],
        "advice": result.advice,
    }


def _unavailable(advice: str) -> dict[str, Any]:
    return {
        "strategy_id": STRATEGY_ID,
        "status": STATUS,
        "action": "UNAVAILABLE",
        "ratio": None,
        "percentile": None,
        "growth_weight": None,
        "sample_size": 0,
        "advice": advice,
    }


def _closes(bars: Any) -> dict[str, float]:
    points: dict[str, float] = {}
    for bar in bars or []:
        if isinstance(bar, Mapping):
            day, close = bar.get("date"), bar.get("close")
        else:
            day, close = getattr(bar, "date", None), getattr(bar, "close", None)
        if day and isinstance(close, (int, float)) and close > 0:
            points[str(day)] = float(close)
    return points


__all__ = ["GROWTH_KEY", "DIVIDEND_KEY", "reading_from_bars"]
