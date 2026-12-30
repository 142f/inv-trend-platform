"""Standalone ChiNext / CSI Dividend ratio advice.

Independent of the turtle, EMA and research-grid strategies. This module does
not register a signal, place an order, or read any other strategy state.
It answers one question: given the two close series, what single action does
this ratio justify right now.

Status is RESEARCH_ONLY. Twelve years of history contain about five
independent switches, so the output is a position-scale suggestion, not a
certified alpha signal.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Sequence

STRATEGY_ID = "chinext-dividend-ratio-v1"
STATUS = "RESEARCH_ONLY"
WINDOW = 2440
MIN_HISTORY = 750
MA_WINDOW = 20
COOLDOWN_BARS = 63

_GROWTH = "GROWTH"
_DIVIDEND = "DIVIDEND"
_HOLD = "HOLD"
_DEFER = "DEFER"
_REPORT = "REPORT"


@dataclass(frozen=True, slots=True)
class RatioAdvice:
    """One recommendation. advice is the only sentence a caller should show."""

    strategy_id: str
    status: str
    ratio: float
    percentile: float
    action: str
    growth_weight: float | None
    advice: str

    @property
    def recommendation(self) -> str:
        return self.advice


def advise(
    growth_close: Sequence[float],
    dividend_close: Sequence[float],
    *,
    window: int = WINDOW,
    min_history: int = MIN_HISTORY,
    ma_window: int = MA_WINDOW,
    confirm: bool = True,
    last_action: str | None = None,
    bars_since_switch: int | None = None,
    cooldown_bars: int = COOLDOWN_BARS,
) -> RatioAdvice:
    """Return the single monthly recommendation for the latest aligned close."""

    ratio = _ratio(growth_close, dividend_close)
    if window < min_history or min_history < ma_window or ma_window < 2:
        raise ValueError("window, min_history and ma_window are inconsistent")
    if len(ratio) < min_history:
        raise ValueError(
            f"need at least {min_history} aligned closes, got {len(ratio)}"
        )
    sample = ratio[-window:]
    latest = sample[-1]
    percentile = sum(value <= latest for value in sample) / len(sample)
    side, weight = _band(percentile)
    action = side
    if side != _HOLD and confirm and not _confirmed(ratio, ma_window, weight):
        action = _DEFER
        weight = None
    elif side != _HOLD and _cooling(
        side, last_action, bars_since_switch, cooldown_bars
    ):
        action = _DEFER
        weight = None
    return RatioAdvice(
        strategy_id=STRATEGY_ID,
        status=STATUS,
        ratio=latest,
        percentile=percentile,
        action=action,
        growth_weight=weight,
        advice=_sentence(action, percentile, weight),
    )


def _ratio(
    growth_close: Sequence[float], dividend_close: Sequence[float]
) -> list[float]:
    if len(growth_close) != len(dividend_close):
        raise ValueError("growth and dividend closes must have the same length")
    if not growth_close:
        raise ValueError("close series must not be empty")
    out: list[float] = []
    for growth, dividend in zip(growth_close, dividend_close):
        if not math.isfinite(growth) or not math.isfinite(dividend):
            raise ValueError("closes must be finite")
        if growth <= 0 or dividend <= 0:
            raise ValueError("closes must be positive")
        out.append(growth / dividend)
    return out


def _band(percentile: float) -> tuple[str, float | None]:
    if percentile <= 0.15:
        return _GROWTH, 1.0
    if percentile <= 0.25:
        return _GROWTH, 0.75
    if percentile >= 0.85:
        return _DIVIDEND, 0.0
    if percentile >= 0.75:
        return _DIVIDEND, 0.25
    return _HOLD, None


def _confirmed(
    ratio: Sequence[float], ma_window: int, weight: float | None
) -> bool:
    if weight is None:
        return True
    ma = sum(ratio[-ma_window:]) / ma_window
    latest = ratio[-1]
    if weight > 0.5:
        return latest > ma
    return latest < ma


def _cooling(
    side: str,
    last_action: str | None,
    bars_since_switch: int | None,
    cooldown_bars: int,
) -> bool:
    if last_action not in {_GROWTH, _DIVIDEND} or bars_since_switch is None:
        return False
    if cooldown_bars < 0 or bars_since_switch < 0:
        raise ValueError("cooldown and bars_since_switch must be non-negative")
    return side != last_action and bars_since_switch < cooldown_bars


def _sentence(action: str, percentile: float, weight: float | None) -> str:
    rank = f"{percentile * 100:.0f}%"
    if action == _HOLD:
        return (
            f"10年分位 {rank}，落在无信号区。"
            "建议：不动，维持现有成长与红利比例。"
        )
    if action == _DEFER:
        return (
            f"10年分位 {rank} 已进入调仓区，但确认或冷却未通过。"
            "建议：本月不动，顺延到下一次月度审视。"
        )
    assert weight is not None
    growth = f"{weight * 100:.0f}%"
    dividend = f"{(1 - weight) * 100:.0f}%"
    if weight >= 0.5:
        return (
            f"10年分位 {rank}，创业板相对红利偏便宜。"
            f"建议：成长 {growth}、红利 {dividend}，分三批，批与批间隔至少 8%。"
        )
    return (
        f"10年分位 {rank}，创业板相对红利偏贵。"
        f"建议：成长 {growth}、红利 {dividend}，分批减，卖完不追。"
    )


def report(
    growth_close: Sequence[float],
    dividend_close: Sequence[float],
) -> RatioAdvice:
    """Reference reading for whatever history is actually present.

    Ten-year bands are used only when at least MIN_HISTORY closes exist.
    A shorter snapshot still returns the ratio and its in-sample percentile,
    and the advice is explicitly not a rebalance.
    """

    ratio = _ratio(growth_close, dividend_close)
    if len(ratio) < MA_WINDOW:
        raise ValueError(f"need at least {MA_WINDOW} aligned closes, got {len(ratio)}")
    if len(ratio) >= MIN_HISTORY:
        return advise(growth_close, dividend_close)
    latest = ratio[-1]
    percentile = sum(value <= latest for value in ratio) / len(ratio)
    return RatioAdvice(
        strategy_id=STRATEGY_ID,
        status=STATUS,
        ratio=latest,
        percentile=percentile,
        action=_REPORT,
        growth_weight=None,
        advice=(
            f"比值 {latest:.4f}，样本内分位 {percentile * 100:.1f}%"
            f"（{len(ratio)} 个交易日，不足 {MIN_HISTORY} 日的十年窗口）。"
            "建议：只作参考，不调仓。"
        ),
    )


__all__ = ["STRATEGY_ID", "STATUS", "RatioAdvice", "advise", "report"]
