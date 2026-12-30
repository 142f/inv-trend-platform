"""市场面板与管理闸门的阈值注册表（配置与代码分离的单一入口）。

历史状态：这些数值曾硬编码在 application/market_panels/市场聚合.py 里
（NEAR_TRIGGER_PCT、ADX_STRONG、温度权重 0.4/0.3/0.3）。改动口径只能改源码，
无法审计也无法按部署覆盖。本模块把它们收进 YAML，并保留"缺省即旧值"的语义：
没有配置文件时行为与改前逐字节相同。

用法：
    from inv_trend.config.thresholds import DEFAULT
    DEFAULT.near_trigger_pct

    from inv_trend.config.thresholds import load_thresholds
    thresholds = load_thresholds(Path("configs/market_thresholds.yaml"))
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

PACKAGE_YAML = Path(__file__).with_name("market_thresholds.yaml")


@dataclass(frozen=True)
class MarketPanelThresholds:
    """市场面板口径参数：改这里或改 YAML，不再改业务代码。"""

    near_trigger_pct: float = 2.0
    adx_strong: float = 25.0
    degraded_min_valid_ratio: float = 0.6
    temperature_weights: tuple[float, float, float] = (0.4, 0.3, 0.3)
    # 状态滞回与市场状态判定（决策口径，不是展示口径）：
    # confirm_bars 由 scripts/状态滞回评估_v1.py 在 60 标的 / 27,992 根 bar 上标定。
    regime_confirm_bars: int = 3
    regime_adx_strong_offset: float = 10.0
    efficiency_window: int = 20

    def __post_init__(self) -> None:
        if self.near_trigger_pct < 0:
            raise ValueError("near_trigger_pct must be >= 0")
        if self.adx_strong < 0:
            raise ValueError("adx_strong must be >= 0")
        if not 0.0 <= self.degraded_min_valid_ratio <= 1.0:
            raise ValueError("degraded_min_valid_ratio must be within [0, 1]")
        weights = tuple(float(value) for value in self.temperature_weights)
        if len(weights) != 3:
            raise ValueError("temperature_weights needs exactly 3 weights")
        if any(value < 0 for value in weights):
            raise ValueError("temperature_weights must be non-negative")
        if abs(sum(weights) - 1.0) > 1e-9:
            raise ValueError("temperature_weights must sum to 1.0")
        if self.regime_confirm_bars < 1:
            raise ValueError("regime_confirm_bars must be >= 1")
        if self.regime_adx_strong_offset < 0:
            raise ValueError("regime_adx_strong_offset must be >= 0")
        if self.efficiency_window < 2:
            raise ValueError("efficiency_window must be >= 2")


DEFAULT = MarketPanelThresholds()


def from_mapping(payload: Mapping[str, Any] | None, *, base: MarketPanelThresholds | None = None) -> MarketPanelThresholds:
    """Overlay a mapping (already parsed YAML) on top of an existing instance."""

    thresholds = base or DEFAULT
    if not payload:
        return thresholds
    section = payload.get("market_panel", payload)
    if not isinstance(section, Mapping):
        raise ValueError("market_panel section must be a mapping")
    weights: tuple[float, float, float] = thresholds.temperature_weights
    raw_weights = section.get("temperature_weights")
    if isinstance(raw_weights, Mapping):
        weights = (
            float(raw_weights.get("macd_long", weights[0])),
            float(raw_weights.get("above_ema55", weights[1])),
            float(raw_weights.get("breakout_balance", weights[2])),
        )
    return MarketPanelThresholds(
        near_trigger_pct=float(section.get("near_trigger_pct", thresholds.near_trigger_pct)),
        adx_strong=float(section.get("adx_strong", thresholds.adx_strong)),
        degraded_min_valid_ratio=float(
            section.get("degraded_min_valid_ratio", thresholds.degraded_min_valid_ratio)
        ),
        temperature_weights=weights,
        regime_confirm_bars=int(section.get("regime_confirm_bars", thresholds.regime_confirm_bars)),
        regime_adx_strong_offset=float(
            section.get("regime_adx_strong_offset", thresholds.regime_adx_strong_offset)
        ),
        efficiency_window=int(section.get("efficiency_window", thresholds.efficiency_window)),
    )


def load_thresholds(path: str | Path | None = None) -> MarketPanelThresholds:
    """Load thresholds from a YAML file; a missing path keeps the defaults."""

    candidate = Path(path) if path is not None else PACKAGE_YAML
    if not candidate.is_file():
        return DEFAULT
    payload = yaml.safe_load(candidate.read_text(encoding="utf-8"))
    return from_mapping(payload if isinstance(payload, Mapping) else None)


@dataclass(frozen=True)
class IndexReversalBasis:
    """上证月线 250 均线反转依据。锚点是核对值，不是永久价位。"""

    symbol: str
    name: str
    timeframe: str
    price: str
    method: str
    period: int
    role: str
    hold_rule: str
    invalidation: str
    not_daily_session_ma: bool
    anchor_date: str
    anchor_close: float
    anchor_value: float
    currently_triggered: bool

    def __post_init__(self) -> None:
        if self.symbol != "SH000001" or self.name != "上证指数":
            raise ValueError("index reversal basis is SH000001 only")
        if self.timeframe != "monthly" or self.price != "month_end_close" or self.method != "sma":
            raise ValueError("index reversal basis must be the monthly close SMA")
        if self.period != 250:
            raise ValueError("period must be 250 months, not 250 sessions")
        if self.not_daily_session_ma is not True:
            raise ValueError("not_daily_session_ma must stay true")
        if self.role != "important_reversal_basis":
            raise ValueError("role must be important_reversal_basis")
        if self.hold_rule != "monthly_close_at_or_above":
            raise ValueError("hold_rule must be monthly_close_at_or_above")
        if self.invalidation != "monthly_close_below":
            raise ValueError("invalidation must be monthly_close_below")
        if self.anchor_date != "2026-12-24":
            raise ValueError("anchor_date must be 2026-12-24")
        if not (self.anchor_close > self.anchor_value > 0):
            raise ValueError("anchor close must sit above a positive line")
        if self.currently_triggered is not False:
            raise ValueError("currently_triggered must be false")


def load_index_reversal(path: str | Path | None = None) -> IndexReversalBasis:
    """Read the packaged reversal basis. A missing section is an error."""

    candidate = Path(path) if path is not None else PACKAGE_YAML
    payload = yaml.safe_load(candidate.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping):
        raise ValueError("index reversal config must be a mapping")
    section = payload.get("index_reversal")
    if not isinstance(section, Mapping):
        raise ValueError("index_reversal section is required")
    return IndexReversalBasis(
        symbol=str(section["symbol"]),
        name=str(section["name"]),
        timeframe=str(section["timeframe"]),
        price=str(section["price"]),
        method=str(section["method"]),
        period=int(section["period"]),
        role=str(section["role"]),
        hold_rule=str(section["hold_rule"]),
        invalidation=str(section["invalidation"]),
        not_daily_session_ma=bool(section["not_daily_session_ma"]),
        anchor_date=str(section["anchor_date"]),
        anchor_close=float(section["anchor_close"]),
        anchor_value=float(section["anchor_value"]),
        currently_triggered=bool(section["currently_triggered"]),
    )


def _is_bool_like(value: Any) -> bool:
    if isinstance(value, bool):
        return True
    cls = type(value)
    return cls.__module__ == "numpy" and cls.__name__ == "bool_"


def _require_non_empty_str(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a non-empty string")
    text = value.strip()
    if not text:
        raise ValueError(f"{field} must be a non-empty string")
    return text


def _require_finite_float(value: Any, field: str) -> float:
    if _is_bool_like(value):
        raise ValueError(f"{field} must be a finite number, not bool")
    if isinstance(value, (str, bytes)):
        raise ValueError(f"{field} must be a finite number, not string")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field} must be finite")
    return number


def _require_iso_date(value: Any, field: str) -> str:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    text = _require_non_empty_str(value, field)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field} must be a YYYY-MM-DD date") from exc
    if parsed.isoformat() != text:
        raise ValueError(f"{field} must be a YYYY-MM-DD date")
    return text


def _normalize_history(
    history: Iterable[float], *, require_positive: bool = False
) -> list[float]:
    if isinstance(history, (str, bytes)) or not isinstance(history, Iterable):
        raise ValueError("history must be an iterable of numbers")
    cleaned: list[float] = []
    for item in history:
        if _is_bool_like(item):
            raise ValueError("history observations must be numbers, not bool")
        if isinstance(item, (str, bytes)):
            raise ValueError("history observations must be numbers, not string")
        try:
            value = float(item)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("history observations must be numbers") from exc
        if require_positive and not math.isnan(value) and value <= 0:
            raise ValueError("history PE observations must be positive")
        if not math.isfinite(value):
            continue
        cleaned.append(value)
    return cleaned


@dataclass(frozen=True)
class ValuationReading:
    series_id: str
    definition: str
    source: str
    as_of: str
    name: str
    pe: float
    percentile_status: str
    percentile_window: str | None

    def __post_init__(self) -> None:
        if self.series_id not in {"sse_prior_year_ex_loss", "wind_pe_ttm"}:
            raise ValueError("unknown valuation series")
        object.__setattr__(
            self, "definition", _require_non_empty_str(self.definition, "definition")
        )
        object.__setattr__(self, "source", _require_non_empty_str(self.source, "source"))
        object.__setattr__(self, "as_of", _require_iso_date(self.as_of, "as_of"))
        object.__setattr__(self, "name", _require_non_empty_str(self.name, "name"))
        pe = _require_finite_float(self.pe, "pe")
        if pe <= 0:
            raise ValueError("pe must be a finite positive number")
        object.__setattr__(self, "pe", pe)
        if self.percentile_status != "missing" or self.percentile_window is not None:
            raise ValueError("percentile stays missing until a same-definition history is supplied")


class _StrictSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate keys within any mapping."""


def _construct_strict_mapping(
    loader: _StrictSafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            exists = key in mapping
        except TypeError as exc:
            raise ValueError(f"unhashable YAML key: {key!r}") from exc
        if exists:
            raise ValueError(f"duplicate YAML key: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_strict_mapping,
)


def load_valuation_references(path: str | Path | None = None) -> tuple[ValuationReading, ...]:
    """Read the packaged PE anchors. They do not carry a computed percentile."""

    candidate = Path(path) if path is not None else PACKAGE_YAML
    try:
        payload = yaml.load(candidate.read_text(encoding="utf-8"), Loader=_StrictSafeLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"invalid valuation YAML: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise ValueError("valuation config must be a mapping")
    section = payload.get("valuation_references")
    if not isinstance(section, Mapping):
        raise ValueError("valuation_references section is required")
    if section.get("percentile_method") != "trailing_midrank_current_included":
        raise ValueError("percentile_method must be trailing_midrank_current_included")
    series = section.get("series")
    if not isinstance(series, list) or not series:
        raise ValueError("valuation series are required")
    readings: list[ValuationReading] = []
    seen_series: set[str] = set()
    seen_keys: set[tuple[str, str]] = set()
    for item in series:
        if not isinstance(item, Mapping):
            raise ValueError("valuation series must be a mapping")
        series_id = _require_non_empty_str(item.get("id"), "series.id")
        if series_id in seen_series:
            raise ValueError(f"duplicate valuation series: {series_id}")
        seen_series.add(series_id)
        definition = _require_non_empty_str(item.get("definition"), "definition")
        source = _require_non_empty_str(item.get("source"), "source")
        as_of = _require_iso_date(item.get("as_of"), "as_of")
        percentile_status = _require_non_empty_str(
            item.get("percentile_status"), "percentile_status"
        )
        percentile_window = item.get("percentile_window")
        rows = item.get("readings")
        if not isinstance(rows, list) or not rows:
            raise ValueError("valuation readings are required")
        for row in rows:
            if not isinstance(row, Mapping):
                raise ValueError("valuation reading entry must be a mapping")
            name = _require_non_empty_str(row.get("name"), "name")
            key = (series_id, name)
            if key in seen_keys:
                raise ValueError(f"duplicate valuation reading: {series_id}/{name}")
            seen_keys.add(key)
            pe = _require_finite_float(row.get("pe"), "pe")
            readings.append(
                ValuationReading(
                    series_id=series_id,
                    definition=definition,
                    source=source,
                    as_of=as_of,
                    name=name,
                    pe=pe,
                    percentile_status=percentile_status,
                    percentile_window=percentile_window,
                )
            )
    return tuple(readings)


def midrank_percentile(reading: float, history: Sequence[float]) -> float:
    """Same mid-rank as rolling_percentile, with the current reading included once.

    ``history`` is prior observations of the same PE definition. It must not
    already contain this reading. Non-finite history entries (NaN, inf, -inf)
    are dropped, i.e. treated as missing observations rather than as values.

    Known divergence: ``core.math_utils.rolling_percentile`` additionally
    requires the trailing window to hold ``lookback`` **finite** observations,
    so a window containing a gap returns NaN instead of ranking the remaining
    samples. The two agree on clean windows and on any window with enough
    finite observations; they differ only when history is dirty and short.
    Callers that need "same number, or nothing" semantics must check
    ``rolling_percentile`` directly instead of relying on this function.
    """

    current = _require_finite_float(reading, "reading")
    sample = [current, *_normalize_history(history)]
    if len(sample) < 2:
        raise ValueError("percentile needs at least 2 same-definition observations")
    less = sum(1 for value in sample if value < current)
    equal = sum(1 for value in sample if value == current)
    return (less + equal / 2.0) / len(sample)


def percentile_for_reading(
    reading: ValuationReading,
    history: Sequence[float],
    *,
    history_series_id: str,
    history_name: str,
) -> float:
    if history_series_id != reading.series_id:
        raise ValueError("PE definitions must not be mixed")
    if history_name != reading.name:
        raise ValueError("index names must match for PE percentile")
    cleaned = _normalize_history(history, require_positive=True)
    return midrank_percentile(reading.pe, cleaned)


__all__ = [
    "DEFAULT",
    "IndexReversalBasis",
    "MarketPanelThresholds",
    "ValuationReading",
    "from_mapping",
    "load_index_reversal",
    "load_thresholds",
    "load_valuation_references",
    "midrank_percentile",
    "percentile_for_reading",
]
