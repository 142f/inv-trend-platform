"""纯函数服务层：过滤/搜索/切片/指标派生。无 IO，便于单测与前端对齐口径。"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any, Iterable

from inv_trend.data.market_snapshot import expected_trading_day

NULL_TEXT = "—"

_A_MARKETS = {"A", "AS", "CN", "SH", "SZ"}
_HK_MARKETS = {"HK", "HKG"}
_US_MARKETS = {"US", "USA"}
_A_SUFFIX_RE = re.compile(r"(\d{6})\.(?:SH|SS|SZ)")
_A_PREFIX_RE = re.compile(r"(?:SH|SZ)(\d{6})")
_HK_SYMBOL_RE = re.compile(r"(\d{1,5})(?:\.HK)?")
_US_SEPARATOR_RE = re.compile(r"[A-Z0-9]+[-/][A-Z0-9]+")


def is_null(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and value != value:  # NaN
        return True
    return False


def canonical_symbol(market: str | None, symbol: str | None) -> tuple[str, str]:
    """把路由/自选股代码归一为快照使用的市场与裸代码。

    只处理已明确的交易所格式；无法识别的代码保留去空格、大写后的原值，
    不猜测市场、后缀或补零规则，避免把 404/503 变成错误命中。
    """
    raw_market = str(market or "").strip().upper()
    raw_symbol = str(symbol or "").strip().upper()

    if raw_market in _A_MARKETS:
        normalized_market = "A"
        normalized_symbol = raw_symbol
        suffix = _A_SUFFIX_RE.fullmatch(normalized_symbol)
        if suffix:
            normalized_symbol = suffix.group(1)
        else:
            prefix = _A_PREFIX_RE.fullmatch(normalized_symbol)
            if prefix:
                normalized_symbol = prefix.group(1)
        return normalized_market, normalized_symbol

    if raw_market in _HK_MARKETS:
        normalized_symbol = raw_symbol
        match = _HK_SYMBOL_RE.fullmatch(normalized_symbol)
        if match:
            normalized_symbol = match.group(1).zfill(5)
        return "HK", normalized_symbol

    if raw_market in _US_MARKETS:
        normalized_symbol = raw_symbol
        if _US_SEPARATOR_RE.fullmatch(normalized_symbol):
            normalized_symbol = normalized_symbol.replace("-", ".").replace("/", ".")
        return "US", normalized_symbol

    return raw_market, raw_symbol


def symbol_candidates(market: str | None, symbol: str | None) -> list[tuple[str, str]]:
    """按「原样优先、归一化兜底」返回候选键，供路由逐级尝试。

    原样优先是必要的：A 股指数 `SH000001`（上证指数）归一化后会变成 `000001`
    （平安银行），只保留归一化结果会把指数行情换成个股行情。
    """
    raw_market = str(market or "").strip().upper()
    raw_symbol = str(symbol or "").strip().upper()
    canonical_market, canonical_value = canonical_symbol(raw_market, raw_symbol)
    candidates: list[tuple[str, str]] = []
    for item in (
        (canonical_market, raw_symbol),
        (canonical_market, canonical_value),
        (raw_market, raw_symbol),
    ):
        if item[1] and item not in candidates:
            candidates.append(item)
    return candidates


def fmt_number(value: Any, digits: int = 2) -> str:
    if is_null(value):
        return NULL_TEXT
    try:
        return f"{float(value):,.{digits}f}"
    except (TypeError, ValueError):
        return NULL_TEXT


def fmt_percent(value: Any, digits: int = 2) -> str:
    if is_null(value):
        return NULL_TEXT
    try:
        number = float(value)
    except (TypeError, ValueError):
        return NULL_TEXT
    sign = "+" if number > 0 else ""
    return f"{sign}{number:.{digits}f}%"


def parse_symbol_filter(raw: str | None) -> set[tuple[str, str]] | None:
    """解析 "US:AAPL,A:600519" → {("US","AAPL"),("A","600519")}；空值返回 None。"""
    if not raw:
        return None
    out: set[tuple[str, str]] = set()
    for chunk in raw.split(","):
        part = chunk.strip()
        if not part:
            continue
        if ":" in part:
            market, symbol = part.split(":", 1)
        else:
            market, symbol = "", part
        out.add(canonical_symbol(market, symbol))
    return out or None


def filter_quotes(
    rows: Iterable[dict],
    *,
    market: str | None = None,
    query: str | None = None,
    symbols: str | None = None,
    limit: int = 500,
    return_total: bool = False,
) -> list[dict] | tuple[list[dict], int]:
    market_key, _ = canonical_symbol(market, "")
    if market_key in {"", "ALL", "*"}:
        market_key = ""
    needle = (query or "").strip().upper()
    wanted = parse_symbol_filter(symbols)
    result: list[dict] = []
    for row in rows:
        row_market, row_symbol = canonical_symbol(row.get("market"), row.get("symbol"))
        if market_key and row_market != market_key:
            continue
        if wanted is not None:
            if (row_market, row_symbol) not in wanted and ("", row_symbol) not in wanted:
                continue
        if needle:
            haystack = (row_symbol + " " + str(row.get("name") or "")).upper()
            if needle not in haystack:
                continue
        result.append(row)
    result.sort(key=lambda item: (str(item.get("market", "")), str(item.get("symbol", ""))))
    matched_total = len(result)
    page = result[: max(0, limit)]
    if return_total:
        return page, matched_total
    return page


def search_rows(rows: Iterable[dict], query: str, limit: int = 20) -> list[dict]:
    needle = (query or "").strip().upper()
    if not needle:
        return []
    exact: list[dict] = []
    prefix: list[dict] = []
    contains: list[dict] = []
    for row in rows:
        symbol = str(row.get("symbol", "")).upper()
        name = str(row.get("name") or "").upper()
        if symbol == needle:
            exact.append(row)
        elif symbol.startswith(needle):
            prefix.append(row)
        elif needle in symbol or needle in name:
            contains.append(row)
    return (exact + prefix + contains)[: max(0, limit)]


def slice_bars(bars: list[dict], limit: int = 250) -> list[dict]:
    if limit <= 0:
        return []
    return bars[-limit:]


def _parse_iso_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        try:
            return datetime.fromisoformat(text.replace("Z", "+00:00")).date()
        except ValueError:
            return None


def build_fresh_meta(meta: dict, now_utc: datetime | None = None) -> dict:
    """在快照 meta 副本上追加实时新鲜度字段，不污染 SnapshotStore 缓存。

    stale_days 为 as_of 到当前期望收盘日的自然日差；当前交易日历只按周末
    回退，未接入法定节假日，因此不声称是真实交易日计数。
    """
    now = now_utc or datetime.now(timezone.utc)
    fresh = dict(meta)
    markets = dict(meta.get("markets") or {})
    fresh_markets: dict[str, dict] = {}

    for raw_market, raw_market_meta in markets.items():
        market_meta = dict(raw_market_meta or {})
        market, _ = canonical_symbol(raw_market, "")
        as_of_date = _parse_iso_date(market_meta.get("as_of"))
        expected_live: str | None = None
        stale_days: int | None = None

        if as_of_date is not None:
            expected_live = expected_trading_day(
                market,
                as_of_date.isoformat(),
                now,
            )
            live_date = _parse_iso_date(expected_live)
            if live_date is not None:
                stale_days = (live_date - as_of_date).days

        market_meta["expected_trading_day_live"] = expected_live
        market_meta["stale_days"] = stale_days
        fresh_markets[str(raw_market)] = market_meta

    fresh["markets"] = fresh_markets
    fresh["checked_at"] = now.isoformat()
    return fresh


def derive_stats(quote: dict) -> list[dict]:
    """按快照字段派生详情页指标卡；缺失字段保留 NULL 占位。"""
    raw_digits = quote.get("price_digits")
    if raw_digits is None or (isinstance(raw_digits, str) and not raw_digits.strip()):
        digits = 2
    else:
        try:
            digits = int(raw_digits)
        except (TypeError, ValueError):
            digits = 2
    return [
        {"label": "今开", "value": fmt_number(quote.get("open"), digits)},
        {"label": "最高", "value": fmt_number(quote.get("high"), digits)},
        {"label": "最低", "value": fmt_number(quote.get("low"), digits)},
        {"label": "昨收", "value": fmt_number(quote.get("prev_close"), digits)},
        {"label": "成交量", "value": fmt_number(quote.get("volume"), 0)},
        {"label": "成交额", "value": fmt_number(quote.get("turnover"), 0)},
        {"label": "涨跌额", "value": fmt_number(quote.get("change"), digits)},
        {"label": "涨跌幅", "value": fmt_percent(quote.get("change_pct"))},
        {"label": "所属行业", "value": quote.get("industry") or NULL_TEXT},
        {"label": "数据截止", "value": quote.get("as_of") or NULL_TEXT},
    ]


def describe_gaps(quote: dict, market_meta: dict | None) -> list[str]:
    """把「源未提供」的字段如实列出，供前端展示，禁止静默补零。"""
    gaps: list[str] = []
    required = ("open", "high", "low", "prev_close", "volume", "turnover")
    missing = [field for field in required if is_null(quote.get(field))]
    if missing:
        gaps.append("以下字段数据源未提供：" + "、".join(missing))
    if is_null(quote.get("industry")):
        gaps.append("行业分类：当前快照未接入，标 NULL")
    if market_meta:
        for field in market_meta.get("missing_fields") or []:
            gaps.append(f"{field}：市场级缺口（{market_meta.get('source') or '来源未知'}）")
    return gaps


_BOOL_TEXT: dict[bool, str] = {True: "是", False: "否"}


def fmt_indicator(value: Any, digits: int = 2, suffix: str = "") -> str:
    """指标卡格式化：布尔→是/否，缺失→NULL 文本，绝不补零或插值。"""
    if isinstance(value, bool):
        return _BOOL_TEXT[value]
    if is_null(value):
        return NULL_TEXT
    try:
        number = float(value)
    except (TypeError, ValueError):
        return NULL_TEXT
    return f"{number:,.{digits}f}{suffix}"


def indicator_direction(value: Any) -> str | None:
    """数值方向 → 前端涨跌色类名；布尔与缺失不给颜色（避免误导）。"""
    if isinstance(value, bool) or is_null(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 0:
        return "up"
    if number < 0:
        return "down"
    return None


def indicator_groups(metrics: dict) -> list[dict]:
    """把 data.indicators.trend_metrics() 的结果整理成分组指标卡。

    口径约束：只搬运已算出的值，缺失一律 NULL 文本；样本不足由 missing
    字段说明，不在前端暗示「没突破」等于「数据完整」。
    """

    def item(label: str, value: Any, digits: int = 2, suffix: str = "", colored: bool = False) -> dict:
        return {"label": label, "value": fmt_indicator(value, digits, suffix), "cls": indicator_direction(value) if colored else None}

    def flag(label: str, value: Any) -> dict:
        return {"label": label, "value": fmt_indicator(value), "cls": None if value is None else ("up" if value else "down")}

    return [
        {"title": "趋势结构", "items": [
            item("收盘", metrics.get("close")),
            item("SMA20", metrics.get("sma_20")),
            item("SMA50", metrics.get("sma_50")),
            item("SMA200", metrics.get("sma_200")),
            item("EMA20", metrics.get("ema_20")),
            flag("站上 SMA20", metrics.get("above_sma_20")),
            flag("站上 SMA50", metrics.get("above_sma_50")),
            flag("站上 SMA200", metrics.get("above_sma_200")),
            item("趋势评分", metrics.get("trend_score"), 2, " 分"),
        ]},
        {"title": "动量", "items": [
            item("20 日动量", metrics.get("momentum_20_pct"), 2, "%", True),
            item("60 日动量", metrics.get("momentum_60_pct"), 2, "%", True),
            item("120 日动量", metrics.get("momentum_120_pct"), 2, "%", True),
            item("距 252 日高点", metrics.get("drawdown_from_252d_high_pct"), 2, "%", True),
        ]},
        {"title": "波动", "items": [
            item("20 日波动率", metrics.get("volatility_20_pct"), 2, "%"),
            item("60 日波动率", metrics.get("volatility_60_pct"), 2, "%"),
            item("ATR14", metrics.get("atr_14")),
            item("ATR 占价比", metrics.get("atr_pct"), 2, "%"),
        ]},
        {"title": "区间与突破", "items": [
            item("20 日高", metrics.get("high_20")),
            item("55 日高", metrics.get("high_55")),
            item("20 日低", metrics.get("low_20")),
            item("55 日低", metrics.get("low_55")),
            flag("突破 20 日高", metrics.get("breakout_20")),
            flag("突破 55 日高", metrics.get("breakout_55")),
            flag("跌破 20 日低", metrics.get("breakdown_20")),
        ]},
    ]

