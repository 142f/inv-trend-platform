"""决策卡：把一个标的的既有指标压成「一句话结论 + 依据 + 触发条件 + 失效条件」。

设计约束（本轮抬「3 分钟回答今天做什么」用）：

* **不新增策略数学**。结论只由 ``data.indicators.trend_metrics()`` 已有字段按固定阈值
  分类得到，阈值全部集中在下面的常量里，可被测试逐条锁死。
* **数据不足就不给结论**：日线少于 ``MIN_BARS`` 或 ``warmup_ok=False`` 时返回
  ``status="insufficient_data"``，``stance="unknown"``，页面必须显示「无结论」。
* 每条结论都带 ``data_time``（快照交易日 + 最后一根 K 线日期 + 数据根数），
  以及 ``trigger`` / ``invalidation``，避免「只给方向不给条件」。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from inv_trend.data.indicators import trend_metrics
from inv_trend.webapi import service

SCHEMA = "decision_card/v1"
MIN_BARS = 60
DEEP_BAR_COUNT = 120

STANCE_BULL = "bullish"
STANCE_NEUTRAL = "neutral"
STANCE_BEAR = "bearish"
STANCE_UNKNOWN = "unknown"

STANCE_LABEL = {
    STANCE_BULL: "趋势向上",
    STANCE_NEUTRAL: "震荡",
    STANCE_BEAR: "趋势转弱",
    STANCE_UNKNOWN: "无结论",
}


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:
        return None
    return number


def _pct(value: float | None, digits: int = 2) -> str:
    return service.fmt_percent(value, digits)


def _ratio_pct(value: float | None, base: float | None) -> float | None:
    if value is None or base in (None, 0):
        return None
    return (value / base - 1.0) * 100.0


def _unknown(market: str, symbol: str, name: str | None, as_of: str | None, reason: str, *, gaps: Sequence[str] = ()) -> dict:
    return {
        "schema": SCHEMA,
        "market": market,
        "symbol": symbol,
        "name": name,
        "as_of": as_of,
        "status": "insufficient_data",
        "stance": STANCE_UNKNOWN,
        "stance_label": STANCE_LABEL[STANCE_UNKNOWN],
        "headline": reason,
        "action": "无结论",
        "evidence": [],
        "trigger": None,
        "invalidation": None,
        "confidence": "low",
        "valuation_note": None,
        "data_time": {"as_of": as_of, "last_bar": None, "bar_count": 0},
        "gaps": list(gaps),
    }


def decision_card(
    market: str,
    symbol: str,
    quote: Mapping[str, Any] | None,
    bars: Sequence[Mapping[str, Any]] | None,
    *,
    fundamentals: Mapping[str, Any] | None = None,
) -> dict:
    """按固定阈值把指标压成一张决策卡。纯函数，无 I/O。"""

    key_market, key_symbol = service.canonical_symbol(market, symbol)
    quoted = dict(quote or {})
    name = quoted.get("name")
    as_of = quoted.get("as_of")
    payload = list(bars or [])

    if len(payload) < MIN_BARS:
        return _unknown(
            key_market,
            key_symbol,
            name,
            as_of,
            f"日线只有 {len(payload)} 根，不足 {MIN_BARS} 根，无法给出结论",
            gaps=[f"样本不足：需要 ≥{MIN_BARS} 根日线，当前 {len(payload)} 根"],
        )

    metrics = trend_metrics(payload, as_of=as_of)
    if not metrics.get("warmup_ok"):
        missing = metrics.get("missing") or []
        return _unknown(
            key_market,
            key_symbol,
            name,
            metrics.get("as_of") or as_of,
            "指标预热未完成（长周期均线样本不足），不给结论",
            gaps=[f"缺失指标：{'、'.join(map(str, missing))}" if missing else "warmup_ok=False"],
        )

    close = _num(metrics.get("close"))
    sma_20 = _num(metrics.get("sma_20"))
    sma_50 = _num(metrics.get("sma_50"))
    sma_200 = _num(metrics.get("sma_200"))
    mom_20 = _num(metrics.get("momentum_20_pct"))
    mom_60 = _num(metrics.get("momentum_60_pct"))
    drawdown = _num(metrics.get("drawdown_from_252d_high_pct"))
    atr_pct = _num(metrics.get("atr_pct"))
    trend_score = _num(metrics.get("trend_score"))
    bar_count = int(metrics.get("bar_count") or len(payload))

    if close is None or sma_20 is None or sma_50 is None:
        return _unknown(
            key_market,
            key_symbol,
            name,
            metrics.get("as_of") or as_of,
            "收盘价或中短期均线缺失，不给结论",
            gaps=["close / sma_20 / sma_50 存在空值"],
        )

    above_20 = bool(metrics.get("above_sma_20"))
    above_50 = bool(metrics.get("above_sma_50"))
    above_200 = metrics.get("above_sma_200")

    # ---- 分类阈值（改动必须同步 tests/webapi/test_fundamentals_decision_v1.py）----
    bearish = (not above_50) and (mom_20 is not None and mom_20 < 0)
    bullish = above_20 and sma_20 > sma_50 and (mom_60 is not None and mom_60 > 0)
    if bearish:
        stance = STANCE_BEAR
        headline = "趋势转弱：不参与，已有持仓按止损处理"
        action = "回避 / 减仓"
        trigger = f"收盘重新站上 SMA50（{service.fmt_number(sma_50)}）并保持 3 个交易日"
        invalidation = f"收盘跌破 SMA20（{service.fmt_number(sma_20)}）即确认走弱"
    elif bullish:
        stance = STANCE_BULL
        if mom_20 is not None and mom_20 < 0:
            # 结构仍多头但短期动量转负：不允许出现「趋势向上」+「动量为负」互相打架的一句话结论
            headline = "趋势结构仍向上，但 20 日动量转负：不追高，等动量回正再加"
            action = "持有不加"
            trigger = f"20 日动量回正且回踩 SMA20（{service.fmt_number(sma_20)}）不破"
        else:
            headline = "趋势向上：可持有，回踩 SMA20 是加分位而不是追高位"
            action = "持有 / 等回踩"
            trigger = f"回踩 SMA20（{service.fmt_number(sma_20)}）不破且 20 日动量仍为正"
        invalidation = f"收盘跌破 SMA50（{service.fmt_number(sma_50)}）转震荡，跌破 SMA200 视为趋势结束"
    else:
        stance = STANCE_NEUTRAL
        strong = above_200 is True and close > sma_20
        headline = "震荡偏强：不追高，等 20 日新高突破" if strong else "震荡：方向未定，等待突破或跌破后的确认"
        action = "观察"
        trigger = f"收盘突破 20 日高（{service.fmt_number(metrics.get('high_20'))}）且量能配合"
        invalidation = f"收盘跌破 20 日低（{service.fmt_number(metrics.get('low_20'))}）转为下行"

    evidence: list[dict] = [
        {"label": "收盘价", "value": service.fmt_number(close), "conclusion": f"{'站上' if above_20 else '低于'} SMA20"},
        {"label": "SMA20 / SMA50", "value": f"{service.fmt_number(sma_20)} / {service.fmt_number(sma_50)}",
         "conclusion": "短中期均线多头排列" if sma_20 > sma_50 else "短中期均线仍空头排列"},
        {"label": "SMA200", "value": service.fmt_number(sma_200),
         "conclusion": "长期趋势之上" if above_200 is True else ("长期趋势之下" if above_200 is False else "长期趋势未知")},
        {"label": "20 日动量", "value": _pct(mom_20), "conclusion": "动量为正" if (mom_20 or 0) > 0 else "动量为负"},
        {"label": "60 日动量", "value": _pct(mom_60), "conclusion": "中期动能" + ("向上" if (mom_60 or 0) > 0 else "向下")},
        {"label": "距 252 日高点", "value": _pct(drawdown), "conclusion": "回撤" + ("较浅" if (drawdown or 0) > -10 else "较深")},
        {"label": "ATR 占价比", "value": _pct(atr_pct), "conclusion": "波动成本"},
        {"label": "趋势评分", "value": service.fmt_number(trend_score, 2) + " 分", "conclusion": "既有 trend_metrics 口径"},
        {"label": "样本", "value": f"{bar_count} 根日线", "conclusion": "指标预热完成"},
    ]

    valuation_note = None
    if fundamentals:
        valuation = fundamentals.get("valuation") or {}
        if valuation.get("status") == "ok":
            valuation_note = (
                f"PE {valuation.get('pe')} 倍，位于美股全库第 {valuation.get('pe_percentile')} 百分位"
                f"（中位数 {valuation.get('median_pe')} 倍）"
            )
        elif fundamentals.get("status") == "unavailable":
            valuation_note = f"估值不可用：{fundamentals.get('reason')}"

    confidence = "medium"
    if bar_count < DEEP_BAR_COUNT or (metrics.get("missing") or []):
        confidence = "low"
    elif above_200 is True and (mom_60 or 0) > 5 and (drawdown is None or drawdown > -15):
        confidence = "high"

    gaps: list[str] = []
    if metrics.get("missing"):
        gaps.append("缺失指标：" + "、".join(map(str, metrics["missing"])))
    if above_200 is None:
        gaps.append("SMA200 不可用：长期趋势未参与判断")
    if atr_pct is None:
        gaps.append("ATR 占价比缺失：无法给出波动成本参考")

    return {
        "schema": SCHEMA,
        "market": key_market,
        "symbol": key_symbol,
        "name": name,
        "as_of": metrics.get("as_of") or as_of,
        "status": "ok",
        "stance": stance,
        "stance_label": STANCE_LABEL[stance],
        "headline": headline,
        "action": action,
        "evidence": evidence,
        "trigger": trigger,
        "invalidation": invalidation,
        "confidence": confidence,
        "valuation_note": valuation_note,
        "data_time": {
            "as_of": metrics.get("as_of") or as_of,
            "last_bar": metrics.get("last_bar"),
            "bar_count": bar_count,
        },
        "gaps": gaps,
    }


def market_breadth(rows: Sequence[Mapping[str, Any]]) -> dict:
    """全市场广度：上涨/下跌/平盘家数，供首页决策卡的一句话结论使用。"""

    up = down = flat = 0
    for row in rows:
        change = _num(row.get("change_pct"))
        if change is None:
            continue
        if change > 0:
            up += 1
        elif change < 0:
            down += 1
        else:
            flat += 1
    total = up + down + flat
    return {
        "up": up,
        "down": down,
        "flat": flat,
        "total": total,
        "up_ratio_pct": round(up / total * 100.0, 1) if total else None,
    }


def market_state(
    indices: Sequence[Mapping[str, Any]],
    index_metrics: Mapping[str, Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
) -> dict:
    """首页「今天市场怎么样」的一句话结论：指数均线状态 + 全市场广度。

    ``index_metrics`` 是 ``{symbol: trend_metrics(...)}``；缺失的指数不参与占比，
    但会在 ``gaps`` 里点名，避免「3/3 站上」这种样本悄悄缩水的漂亮结论。
    """

    breadth = market_breadth(rows)
    above = 0
    known = 0
    gaps: list[str] = []
    detail: list[dict] = []
    for row in indices:
        symbol = str(row.get("symbol") or "")
        metrics = index_metrics.get(symbol) or {}
        flag = metrics.get("above_sma_20")
        name = str(row.get("name") or symbol)
        if flag is None:
            detail.append({"symbol": symbol, "name": name, "above_sma_20": None})
            gaps.append(f"{name}：指数日线不足，未参与 20 日均线统计")
            continue
        known += 1
        if flag:
            above += 1
        detail.append({"symbol": symbol, "name": name, "above_sma_20": bool(flag)})

    ratio = round(above / known * 100.0, 1) if known else None
    up_ratio = breadth.get("up_ratio_pct")
    if ratio is None and up_ratio is None:
        stance = STANCE_UNKNOWN
        headline = "无结论：指数均线与市场广度都不可用"
    else:
        strong = (ratio is not None and ratio >= 60) or (up_ratio is not None and up_ratio >= 60)
        weak = (ratio is not None and ratio <= 40) or (up_ratio is not None and up_ratio <= 40)
        stance = STANCE_BULL if strong and not weak else (STANCE_BEAR if weak else STANCE_NEUTRAL)
        parts = []
        if known:
            parts.append(f"{known} 个指数里 {above} 个站上 20 日均线")
        if up_ratio is not None:
            parts.append(f"全市场上涨家数占比 {up_ratio}%")
        word = {STANCE_BULL: "偏多", STANCE_NEUTRAL: "中性", STANCE_BEAR: "偏弱"}[stance]
        headline = f"市场{word}：" + "，".join(parts) if parts else f"市场{word}"

    evidence = [
        {"label": "指数站上 20 日均线", "value": f"{above}/{known}" if known else "不可用",
         "conclusion": f"占比 {ratio}%" if ratio is not None else "样本缺失"},
        {"label": "上涨 / 下跌家数", "value": f"{breadth['up']} / {breadth['down']}",
         "conclusion": f"上涨占比 {up_ratio}%" if up_ratio is not None else "无法计算"},
    ]
    return {
        "stance": stance,
        "stance_label": STANCE_LABEL[stance],
        "headline": headline,
        "evidence": evidence,
        "breadth": breadth,
        "indices": {"above": above, "known": known, "ratio_pct": ratio, "detail": detail},
        "gaps": gaps,
    }


def index_above_sma20(indicator_payloads: Mapping[str, Mapping[str, Any]]) -> dict:
    """把多个指数的 ``/api/indicators`` 结果汇总成「站上 20 日均线的指数占比」。"""

    above = 0
    known = 0
    detail: list[dict] = []
    for key, payload in indicator_payloads.items():
        flag = None
        for group in payload.get("groups") or []:
            for item in group.get("items") or []:
                if item.get("label") == "站上 SMA20":
                    flag = item.get("value")
        if flag not in {"是", "否"}:
            detail.append({"key": key, "above_sma_20": None})
            continue
        known += 1
        if flag == "是":
            above += 1
        detail.append({"key": key, "above_sma_20": flag == "是"})
    return {
        "above": above,
        "known": known,
        "ratio_pct": round(above / known * 100.0, 1) if known else None,
        "detail": detail,
    }