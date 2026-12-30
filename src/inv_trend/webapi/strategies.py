"""策略注册表读取与服务端求值器（单页工作台 cockpit）。

边界与口径（改动前必读）：

* 本模块是**只读展示适配器**：只消费快照 bars/quote 与成本配置，纯计算、
  无 IO 写、无下单/交易状态路径。注册表与成本文件缺失时由调用方降级为
  ``unavailable``，绝不抛 500、绝不用 0 冒充缺失。
* 为什么可以 import ``inv_trend.core``：``core`` 是纯因果计算层（在线策略、
  成本口径），不依赖 webapi/application；``webapi -> core`` 是经
  ``DECLARED_PACKAGE_EDGES`` 刻意评审新增的下行边。仍然**禁止** import
  ``application/adapters/monitoring/notifications/cli/storage`` 与
  ``sqlite3/duckdb``（见 ``tests/test_architecture_boundaries.py``）。
* 所有求值器只使用**已完成日线**且按时间升序喂入；通道/退出通道取当前 bar
  之前的窗口，不使用当日未来信息。
* 结果结构（``StrategyResult``）字段名与前端 ``frontend/app/cockpit/contract.js``
  锁定，不允许改名；``metrics[].value`` 统一为展示字符串，数值缺失用 ``None``
  配合 gaps 说明，而不是补零。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from inv_trend.core.成本口径_v1 import CostModel, fees
from inv_trend.core.阶段协议_v1 import Bar
from inv_trend.core.在线策略_v1 import Candidate, OnlineFeatures, OnlineStrategy
from inv_trend.data.indicators import atr, ema_metrics

from inv_trend.webapi import service
from inv_trend.webapi.decision import decision_card

REGISTRY_FILENAME = "策略注册表_v1.json"
MIN_BARS = 60
DEFAULT_PORTFOLIO_SYMBOLS = 3

#: 与 config/策略注册表_v1.json 中 turtle/portfolio 的默认参数保持一致。
DEFAULT_LOOKBACK = 55
DEFAULT_EXIT_LOOKBACK = 20
DEFAULT_ATR_PERIOD = 14
DEFAULT_MAX_WEIGHT = 0.95
DEFAULT_TARGET_VOL = 0.15
DEFAULT_EMA_FAST = 20
DEFAULT_EMA_SLOW = 60
DEFAULT_SLOPE_WINDOW = 5


class RegistryMissing(RuntimeError):
    """策略注册表文件缺失、损坏或结构非法；端点据此降级为 unavailable。"""


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------

def load_registry(path: Path | str | None) -> list[dict]:
    """读取策略注册表 JSON。文件缺失/坏 JSON/结构非法均抛 :class:`RegistryMissing`。

    注册表是数据文件而非代码常量：条目顺序即前端展示顺序，id 固定不可改。
    """

    if path is None:
        raise RegistryMissing("未配置策略注册表路径")
    target = Path(path)
    if not target.is_file():
        raise RegistryMissing(f"策略注册表不存在：{target}")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RegistryMissing(f"策略注册表不可读：{exc.__class__.__name__}: {exc}") from exc
    if not isinstance(payload, Mapping):
        raise RegistryMissing("策略注册表结构异常（顶层不是对象）")
    raw_strategies = payload.get("strategies")
    if not isinstance(raw_strategies, list) or not raw_strategies:
        raise RegistryMissing("策略注册表结构异常（strategies 不是非空数组）")

    entries: list[dict] = []
    seen: set[str] = set()
    for item in raw_strategies:
        if not isinstance(item, Mapping):
            raise RegistryMissing("策略注册表存在非对象条目")
        strategy_id = str(item.get("id") or "")
        if not strategy_id:
            raise RegistryMissing("策略注册表存在缺少 id 的条目")
        if strategy_id in seen:
            raise RegistryMissing(f"策略注册表 id 重复：{strategy_id}")
        seen.add(strategy_id)
        entries.append(dict(item))
    return entries


def find_strategy(registry: Sequence[Mapping[str, Any]], strategy_id: str) -> dict | None:
    for item in registry:
        if str(item.get("id")) == strategy_id:
            return dict(item)
    return None


def _param(meta: Mapping[str, Any], key: str, default: Any) -> Any:
    """从注册表 params 中取默认值；params 缺失或字段非法时回退到代码常量。

    注意：回退只用于数值解析容错；注册表本身是唯一展示真源，测试会锁默认值。
    """

    for param in meta.get("params") or []:
        if isinstance(param, Mapping) and param.get("key") == key:
            value = param.get("default", default)
            return value
    return default


def _as_int(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def _as_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if number == number and number > 0 else default


# ---------------------------------------------------------------------------
# 结果结构（字段名与前端 StrategyResult 锁定）
# ---------------------------------------------------------------------------

def _metric(label: str, value: Any, unit: str | None = None, tone: str | None = None) -> dict:
    return {"label": label, "value": value, "unit": unit, "tone": tone}


def target_dict(market: str | None, symbol: str | None, name: str | None) -> dict:
    return {"market": market or None, "symbol": symbol or None, "name": name or None}


# 内部别名（求值器历史调用点保持简短）。
_target = target_dict


def build_result(
    meta: Mapping[str, Any] | None,
    *,
    status: str,
    reason: str | None = None,
    target: Mapping[str, Any] | None = None,
    as_of: str | None = None,
    direction: int | None = None,
    headline: str = "",
    position_hint: dict | None = None,
    metrics: Sequence[Mapping[str, Any]] | None = None,
    evidence: Sequence[str] | None = None,
    series: Sequence[Mapping[str, Any]] | None = None,
    gaps: Sequence[str] | None = None,
    compute: Mapping[str, Any] | None = None,
) -> dict:
    """统一 StrategyResult 信封。任何非 ok 状态都不携带半成品数字（metrics 为空）。"""

    return {
        "strategy": dict(meta) if meta is not None else None,
        "target": dict(target) if target is not None else {"market": None, "symbol": None, "name": None},
        "status": status,
        "reason": reason,
        "as_of": as_of,
        "direction": direction,
        "headline": headline,
        "position_hint": position_hint,
        "metrics": list(metrics or []) if status == "ok" else [],
        "evidence": list(evidence or []) if status == "ok" else [],
        "series": list(series) if status == "ok" and series else None,
        "gaps": list(gaps or []),
        "compute": dict(compute or {}),
    }


def unavailable_result(
    meta: Mapping[str, Any] | None,
    reason: str,
    *,
    target: Mapping[str, Any] | None = None,
    as_of: str | None = None,
    gaps: Sequence[str] | None = None,
    engine: str | None = None,
) -> dict:
    return build_result(
        meta,
        status="unavailable",
        reason=reason,
        target=target,
        as_of=as_of,
        headline=reason,
        gaps=[reason, *(list(gaps or []))],
        compute={"engine": engine} if engine else {},
    )


def insufficient_result(
    meta: Mapping[str, Any] | None,
    reason: str,
    *,
    target: Mapping[str, Any] | None = None,
    as_of: str | None = None,
    gaps: Sequence[str] | None = None,
    engine: str | None = None,
) -> dict:
    return build_result(
        meta,
        status="insufficient_data",
        reason=reason,
        target=target,
        as_of=as_of,
        headline=reason,
        gaps=[reason, *(list(gaps or []))],
        compute={"engine": engine} if engine else {},
    )


# ---------------------------------------------------------------------------
# bars 清洗：升序、去重、构造因果 Bar
# ---------------------------------------------------------------------------

def _clean_ohlc(bars: Sequence[Mapping[str, Any]]) -> list[dict]:
    """按日期升序、同日保留最后一根；丢弃缺字段/非法 OHLC 的 bar。"""

    by_date: dict[str, dict] = {}
    for raw in bars or []:
        date = str(raw.get("date") or "")
        try:
            open_ = float(raw["open"])
            high = float(raw["high"])
            low = float(raw["low"])
            close = float(raw["close"])
            volume = float(raw.get("volume") or 0.0)
        except (TypeError, ValueError, KeyError):
            continue
        if not all(x == x and x > 0 for x in (open_, high, low, close)):
            continue
        if high < low or not (low <= min(open_, close) <= max(open_, close) <= high):
            continue
        by_date[date] = {
            "date": date,
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": volume,
        }
    return [by_date[d] for d in sorted(by_date)]


def _to_engine_bars(clean: Sequence[Mapping[str, Any]], symbol: str) -> list[Bar]:
    """清洗后的日线转 core 因果 Bar；available_at 取交易日收盘，保证严格升序。"""

    engine_bars: list[Bar] = []
    for index, item in enumerate(clean):
        date = item["date"]
        engine_bars.append(Bar(
            symbol=symbol or "UNKNOWN",
            timeframe="D1",
            source="snapshot",
            opened_at=f"{date}T00:00:00+00:00",
            available_at=f"{date}T23:59:59+00:00",
            open=item["open"],
            high=item["high"],
            low=item["low"],
            close=item["close"],
            volume=item["volume"],
            sequence=index,
        ))
    return engine_bars


def _close_series(clean: Sequence[Mapping[str, Any]]) -> list[dict]:
    return [{"x": item["date"], "y": item["close"]} for item in clean if item.get("date")]


# ---------------------------------------------------------------------------
# 求值器 1：趋势决策（复用 decision_card）
# ---------------------------------------------------------------------------

_STANCE_DIRECTION = {"bullish": 1, "bearish": -1, "neutral": 0, "unknown": None}


def evaluate_trend(
    meta: Mapping[str, Any],
    *,
    market: str,
    symbol: str,
    quote: Mapping[str, Any] | None,
    bars: Sequence[Mapping[str, Any]],
    as_of: str | None = None,
    fundamentals: Mapping[str, Any] | None = None,
) -> dict:
    target = _target(market, symbol, (quote or {}).get("name"))
    card = decision_card(market, symbol, quote, bars, fundamentals=fundamentals)
    card_status = card.get("status")
    card_as_of = card.get("as_of") or as_of or (quote or {}).get("as_of")

    if card_status == "insufficient_data":
        return insufficient_result(
            meta,
            card.get("headline") or "日线样本不足，无法给出趋势结论",
            target=target,
            as_of=card_as_of,
            gaps=card.get("gaps"),
            engine="webapi.decision.decision_card",
        )
    if card_status != "ok":
        return build_result(
            meta,
            status="error",
            reason=card.get("headline") or f"决策卡返回异常状态：{card_status}",
            target=target,
            as_of=card_as_of,
            gaps=card.get("gaps"),
            compute={"engine": "webapi.decision.decision_card"},
        )

    metrics = [
        _metric(str(item.get("label") or ""), str(item.get("value") or "—"))
        for item in card.get("evidence") or []
        if isinstance(item, Mapping)
    ]
    evidence: list[str] = []
    for item in card.get("evidence") or []:
        if isinstance(item, Mapping):
            conclusion = str(item.get("conclusion") or "").strip()
            text = f"{item.get('label')}：{item.get('value')}"
            if conclusion:
                text += f"（{conclusion}）"
            evidence.append(text)
    gaps = list(card.get("gaps") or [])
    gaps.append("决策卡未接 sizing：position_hint 恒为 null，不输出仓位/止损/数量")

    return build_result(
        meta,
        status="ok",
        target=target,
        as_of=card_as_of,
        direction=_STANCE_DIRECTION.get(card.get("stance")),
        headline=card.get("headline") or "",
        position_hint=None,
        metrics=metrics,
        evidence=evidence,
        series=None,
        gaps=gaps,
        compute={"engine": "webapi.decision.decision_card"},
    )


# ---------------------------------------------------------------------------
# 求值器 2：海龟突破（core 在线策略 breakout + ATR 止损）
# ---------------------------------------------------------------------------

def _run_breakout_engine(
    engine_bars: Sequence[Bar],
    *,
    lookback: int,
    exit_lookback: int,
    max_weight: float,
    target_vol: float,
) -> dict:
    """逐根喂已完成 bar，返回最后一根的方向/通道/权重/证据与完整权重序列。"""

    candidate = Candidate(
        "breakout",
        lookback,
        exit_lookback=exit_lookback,
        max_weight=max_weight,
        target_volatility=target_vol,
    )
    features = OnlineFeatures(candidate)
    strategy = OnlineStrategy(candidate)

    last_frame = None
    last_signal = None
    weight_path: list[float] = []
    for bar in engine_bars:
        frame = features.update(bar, trace=False)
        signal = strategy.update(frame)
        last_frame = frame
        last_signal = signal
        weight_path.append(float(signal.target_weight))

    if last_frame is None or last_signal is None:
        raise ValueError("没有可回放的日线")

    return {
        "direction": int(last_signal.direction),
        "target_weight": float(last_signal.target_weight),
        "channel_high": last_frame.value("channel_high"),
        "channel_low": last_frame.value("channel_low"),
        "exit_high": last_frame.value("exit_high"),
        "exit_low": last_frame.value("exit_low"),
        "realized_vol": last_frame.value("volatility"),
        "evidence": list(last_signal.evidence),
        "weight_path": weight_path,
        "candidate_id": last_signal.candidate_id,
    }


def evaluate_turtle(
    meta: Mapping[str, Any],
    *,
    market: str,
    symbol: str,
    quote: Mapping[str, Any] | None,
    bars: Sequence[Mapping[str, Any]],
    as_of: str | None = None,
) -> dict:
    target = _target(market, symbol, (quote or {}).get("name"))
    clean = _clean_ohlc(bars)
    if len(clean) < MIN_BARS:
        return insufficient_result(
            meta,
            f"日线只有 {len(clean)} 根，不足 {MIN_BARS} 根，无法计算海龟通道",
            target=target,
            as_of=as_of or (quote or {}).get("as_of"),
            gaps=[f"样本不足：需要 ≥{MIN_BARS} 根日线，当前 {len(clean)} 根"],
            engine="core.在线策略_v1(breakout)",
        )

    lookback = _as_int(_param(meta, "lookback", DEFAULT_LOOKBACK), DEFAULT_LOOKBACK)
    exit_lookback = _as_int(_param(meta, "exit_lookback", DEFAULT_EXIT_LOOKBACK), DEFAULT_EXIT_LOOKBACK)
    atr_period = _as_int(_param(meta, "atr_period", DEFAULT_ATR_PERIOD), DEFAULT_ATR_PERIOD)
    max_weight = _as_float(_param(meta, "max_weight", DEFAULT_MAX_WEIGHT), DEFAULT_MAX_WEIGHT)
    target_vol = _as_float(_param(meta, "target_vol", DEFAULT_TARGET_VOL), DEFAULT_TARGET_VOL)

    engine_bars = _to_engine_bars(clean, symbol)
    result = _run_breakout_engine(
        engine_bars,
        lookback=lookback,
        exit_lookback=exit_lookback,
        max_weight=max_weight,
        target_vol=target_vol,
    )

    last_close = clean[-1]["close"]
    atr_value = atr(clean, atr_period)
    direction = result["direction"]

    stop: float | None = None
    stop_basis = ""
    if atr_value is not None and atr_value > 0:
        if direction == 1:
            stop = last_close - 2.0 * atr_value
            stop_basis = f"多头止损：收盘价 {last_close:.4f} - 2×ATR({atr_period}) {atr_value:.4f}"
        elif direction == -1:
            # 空头镜像：止损在上方；任务给定的 close-2ATR 为多头口径，空头不照搬。
            stop = last_close + 2.0 * atr_value
            stop_basis = f"空头止损（镜像）：收盘价 {last_close:.4f} + 2×ATR({atr_period}) {atr_value:.4f}"
        else:
            stop_basis = f"当前无方向，不输出止损；ATR({atr_period})={atr_value:.4f}"

    weight = abs(result["target_weight"]) if result["target_weight"] != 0 else None
    metrics = [
        _metric("最新收盘", service.fmt_number(last_close), tone="up" if direction == 1 else ("down" if direction == -1 else "flat")),
        _metric(f"ATR({atr_period})", service.fmt_number(atr_value)),
        _metric("通道上沿（前窗）", service.fmt_number(result["channel_high"])),
        _metric("通道下沿（前窗）", service.fmt_number(result["channel_low"])),
        _metric("退出通道上沿", service.fmt_number(result["exit_high"])),
        _metric("退出通道下沿", service.fmt_number(result["exit_low"])),
        _metric("目标权重", f"{weight * 100:.1f}%" if weight is not None else "—"),
        _metric("已实现波动率（年化）", f"{result['realized_vol'] * 100:.1f}%" if result["realized_vol"] is not None else "—"),
    ]

    evidence = list(result["evidence"])
    evidence.append(
        "端口化说明：通道/退出通道只使用当前已完成 bar 之前的窗口，"
        "信号在该 bar 收盘后成立；仅研究展示，不构成下单或持仓指令。"
    )
    if stop_basis:
        evidence.append(stop_basis)

    gaps: list[str] = []
    if atr_value is None:
        gaps.append(f"ATR({atr_period}) 不可用（样本或高低价缺失），止损未计算")
    if result["channel_high"] is None or result["channel_low"] is None:
        gaps.append("通道窗口样本不足，通道上下沿为空")

    # 注意：不能用「字典字面量 + 下标」——三个 f-string 会被立即全部求值，
    # direction=0 且 weight=None 时多头分支仍会做 None*100 而抛错。
    weight_text = f"{weight * 100:.0f}%" if weight is not None else "权重不可用"
    if direction == 1:
        headline = f"海龟突破：收盘站上 {lookback} 日通道上沿，方向偏多（目标权重 {weight_text}）"
    elif direction == -1:
        headline = f"海龟突破：收盘跌破 {lookback} 日通道下沿，方向偏空（目标权重 {weight_text}）"
    else:
        headline = "海龟突破：当前无持仓方向（通道内或触发退出）"

    position_hint = {
        "weight": round(weight, 6) if weight is not None else None,
        "stop": round(stop, 6) if stop is not None else None,
        "qty": None,
        "basis": stop_basis or "无方向；qty 需要账户与现金口径，本端点不提供",
    }

    return build_result(
        meta,
        status="ok",
        target=target,
        as_of=as_of or clean[-1].get("date"),
        direction=direction,
        headline=headline,
        position_hint=position_hint,
        metrics=metrics,
        evidence=evidence,
        series=[{"label": "收盘价", "points": _close_series(clean)}],
        gaps=gaps,
        compute={
            "engine": "core.在线策略_v1(breakout);data.indicators.atr",
            "elapsed_ms": None,
            "candidate_id": result["candidate_id"],
        },
    )


# ---------------------------------------------------------------------------
# 求值器 3：EMA 趋势（展示级交叉口径）
# ---------------------------------------------------------------------------

def evaluate_ema(
    meta: Mapping[str, Any],
    *,
    market: str,
    symbol: str,
    quote: Mapping[str, Any] | None,
    bars: Sequence[Mapping[str, Any]],
    as_of: str | None = None,
) -> dict:
    target = _target(market, symbol, (quote or {}).get("name"))
    clean = _clean_ohlc(bars)
    if len(clean) < MIN_BARS:
        return insufficient_result(
            meta,
            f"日线只有 {len(clean)} 根，不足 {MIN_BARS} 根，无法计算 EMA 趋势",
            target=target,
            as_of=as_of or (quote or {}).get("as_of"),
            gaps=[f"样本不足：需要 ≥{MIN_BARS} 根日线，当前 {len(clean)} 根"],
            engine="data.indicators.ema_metrics",
        )

    fast = _as_int(_param(meta, "fast", DEFAULT_EMA_FAST), DEFAULT_EMA_FAST)
    slow = _as_int(_param(meta, "slow", DEFAULT_EMA_SLOW), DEFAULT_EMA_SLOW)
    slope_window = _as_int(_param(meta, "slope_window", DEFAULT_SLOPE_WINDOW), DEFAULT_SLOPE_WINDOW)

    metrics_raw = ema_metrics(
        clean, fast=fast, slow=slow, slope_window=slope_window
    )
    if metrics_raw.get("ema_slow") is None:
        return insufficient_result(
            meta,
            f"EMA{slow} 预热样本不足，无法判断趋势状态",
            target=target,
            as_of=as_of or clean[-1].get("date"),
            gaps=[f"EMA{slow} 需要至少 {slow} 根日线"],
            engine="data.indicators.ema_metrics",
        )

    state = metrics_raw["state"]
    direction = {"多头": 1, "空头": -1, "纠缠": 0}.get(state)
    metrics = [
        _metric(f"EMA{fast}", service.fmt_number(metrics_raw["ema_fast"])),
        _metric(f"EMA{slow}", service.fmt_number(metrics_raw["ema_slow"])),
        _metric("价差百分比", service.fmt_percent(metrics_raw["spread_pct"])),
        _metric(f"EMA{fast} {slope_window}日斜率", service.fmt_percent(metrics_raw["slope_pct"])),
        _metric("状态", str(state)),
    ]
    evidence = [
        f"EMA{fast}={metrics_raw['ema_fast']:.4f}，EMA{slow}={metrics_raw['ema_slow']:.4f}，"
        f"价差 {metrics_raw['spread_pct']:.2f}%，斜率 {metrics_raw['slope_pct'] if metrics_raw['slope_pct'] is not None else '—'}",
        "展示级交叉口径：只描述当前 EMA 排列与斜率；回测级 EMA 生命周期（金叉/死叉、持仓状态机、退出与费用）"
        "仍在 core.EMA趋势策略，两者不宣称等价。",
    ]
    gaps: list[str] = []
    if metrics_raw.get("slope_pct") is None:
        gaps.append(f"斜率窗口 {slope_window} 日样本不足，状态仅按均线排列判定")
    gaps.append("EMA 展示口径未接仓位/sizing：position_hint 为 null")

    headline = {
        "多头": f"EMA{fast} 位于 EMA{slow} 上方且斜率向上，展示口径为多头",
        "空头": f"EMA{fast} 位于 EMA{slow} 下方且斜率向下，展示口径为空头",
        "纠缠": "EMA 排列与斜率未形成同向确认，展示口径为纠缠",
    }[state]

    return build_result(
        meta,
        status="ok",
        target=target,
        as_of=as_of or clean[-1].get("date"),
        direction=direction,
        headline=headline,
        position_hint=None,
        metrics=metrics,
        evidence=evidence,
        series=[{"label": "收盘价", "points": _close_series(clean)}],
        gaps=gaps,
        compute={"engine": "data.indicators.ema_metrics"},
    )


# ---------------------------------------------------------------------------
# 求值器 4：组合回放（等权净值 + fees() 扣费）
# ---------------------------------------------------------------------------

def _apply_leg_cost(
    nav: float,
    notional: float,
    side: str,
    model: CostModel,
) -> tuple[float, float, float]:
    """单笔腿的费用：fees()（佣金+卖出印花税）+ 滑点成本。返回 (扣费后 nav, 费用, 滑点)。"""

    commission_fee = fees(notional, side, model)
    slippage_cost = notional * model.slippage_bps / 10_000.0
    total = commission_fee + slippage_cost
    return nav - total, commission_fee, slippage_cost


def _simulate_symbol(
    clean: Sequence[Mapping[str, Any]],
    *,
    lookback: int,
    exit_lookback: int,
    max_weight: float,
    target_vol: float,
    model: CostModel,
) -> dict:
    """单标的权重型回放。

    因果约定：第 t 日收益由 t-1 日收盘后确定的目标权重承担；t 日收盘信号产生的
    换手在 t 日收盘按 ``fees()`` 与滑点扣除。权重翻向时拆成「平旧仓 + 开新仓」
    两条腿分别计费（卖出侧印花税由 ``fees`` 处理）。

    返回每日净值、换手腿明细、已平仓段（用于逐笔胜率）。
    """

    engine_bars = _to_engine_bars(clean, str(clean[0].get("symbol") or "")) if clean else []
    engine_out = _run_breakout_engine(
        engine_bars,
        lookback=lookback,
        exit_lookback=exit_lookback,
        max_weight=max_weight,
        target_vol=target_vol,
    )
    weights = engine_out["weight_path"]
    closes = [item["close"] for item in clean]
    dates = [item["date"] for item in clean]

    nav = 1.0
    prev_w = 0.0
    nav_points: list[dict] = []
    legs: list[dict] = []
    closed_trades: list[dict] = []
    seg_start_nav: float | None = None
    seg_start_date: str | None = None
    fees_total = 0.0
    slippage_total = 0.0

    for index, (date, close) in enumerate(zip(dates, closes)):
        if index > 0:
            prev_close = closes[index - 1]
            if prev_close > 0:
                nav *= 1.0 + prev_w * (close / prev_close - 1.0)

        w = weights[index] if index < len(weights) else 0.0

        # 换手（含翻向拆腿），在当日收盘成交。
        if abs(w - prev_w) > 1e-12:
            if prev_w != 0 and (w == 0 or (w > 0) != (prev_w > 0)):
                # 平旧仓
                close_notional = abs(prev_w) * nav
                side = "SELL" if prev_w > 0 else "BUY"
                nav, fee, slip = _apply_leg_cost(nav, close_notional, side, model)
                fees_total += fee
                slippage_total += slip
                legs.append({"date": date, "side": side, "notional": close_notional,
                             "fee": fee, "slippage": slip, "kind": "close"})
                if seg_start_nav is not None:
                    closed_trades.append({
                        "start_date": seg_start_date,
                        "end_date": date,
                        "return_pct": (nav / seg_start_nav - 1.0) * 100.0 if seg_start_nav else None,
                        "win": nav > seg_start_nav,
                    })
                    seg_start_nav = None
                    seg_start_date = None

            if w != 0 and (prev_w == 0 or (w > 0) != (prev_w > 0)):
                # 开新仓（翻向时为第二条腿）
                open_notional = abs(w) * nav
                side = "BUY" if w > 0 else "SELL"
                nav, fee, slip = _apply_leg_cost(nav, open_notional, side, model)
                fees_total += fee
                slippage_total += slip
                legs.append({"date": date, "side": side, "notional": open_notional,
                             "fee": fee, "slippage": slip, "kind": "open"})
                seg_start_nav = nav
                seg_start_date = date

        nav_points.append({"x": date, "y": nav})
        prev_w = w

    wins = sum(1 for trade in closed_trades if trade["win"])
    return {
        "nav_points": nav_points,
        "legs": legs,
        "closed_trades": closed_trades,
        "trade_count": len(closed_trades),
        "wins": wins,
        "fees_total": fees_total,
        "slippage_total": slippage_total,
        "final_nav": nav,
        "last_weight": prev_w,
    }


def _max_drawdown_pct(points: Sequence[Mapping[str, Any]]) -> float | None:
    peak = None
    worst = 0.0
    for point in points:
        value = point.get("y")
        if value is None:
            continue
        peak = value if peak is None else max(peak, value)
        if peak and peak > 0:
            worst = min(worst, value / peak - 1.0)
    return worst * 100.0 if points else None


def evaluate_portfolio(
    meta: Mapping[str, Any],
    *,
    items: Sequence[Mapping[str, Any]],
    cost_model: CostModel,
    as_of: str | None = None,
    min_bars: int = MIN_BARS,
) -> dict:
    """等权合成多标的回放。

    ``items`` 由端点装配：每项 ``{market, symbol, name, bars, missing}``。
    缺失/样本不足的标的进 gaps 并继续；全部不可用时返回 insufficient_data。
    """

    gaps: list[str] = []
    eligible: list[dict] = []
    for item in items:
        market = str(item.get("market") or "")
        symbol = str(item.get("symbol") or "")
        label = f"{market}:{symbol}" if market else symbol
        if item.get("missing"):
            gaps.append(f"{label}：{item['missing']}")
            continue
        clean = _clean_ohlc(item.get("bars") or [])
        if len(clean) < min_bars:
            gaps.append(f"{label}：日线仅 {len(clean)} 根，不足 {min_bars} 根，未参与回放")
            continue
        clean = [{**bar, "symbol": symbol} for bar in clean]
        eligible.append({**item, "clean": clean, "label": label})

    if not eligible:
        return insufficient_result(
            meta,
            "没有任何标的满足回放样本要求，组合净值无法计算",
            target={"market": None, "symbol": None, "name": None},
            as_of=as_of,
            gaps=gaps,
            engine="core.在线策略_v1+core.成本口径_v1",
        )

    lookback = _as_int(_param(meta, "lookback", DEFAULT_LOOKBACK), DEFAULT_LOOKBACK)
    exit_lookback = _as_int(_param(meta, "exit_lookback", DEFAULT_EXIT_LOOKBACK), DEFAULT_EXIT_LOOKBACK)
    max_weight = _as_float(_param(meta, "max_weight", DEFAULT_MAX_WEIGHT), DEFAULT_MAX_WEIGHT)
    target_vol = _as_float(_param(meta, "target_vol", DEFAULT_TARGET_VOL), DEFAULT_TARGET_VOL)

    per_symbol: list[dict] = []
    all_dates: set[str] = set()
    for item in eligible:
        sim = _simulate_symbol(
            item["clean"],
            lookback=lookback,
            exit_lookback=exit_lookback,
            max_weight=max_weight,
            target_vol=target_vol,
            model=cost_model,
        )
        per_symbol.append({"label": item["label"], "name": item.get("name"), **sim})
        all_dates.update(p["x"] for p in sim["nav_points"])

    # 等权：每个标的独立从 1.0 开始，按日期并集前向填充后取算术平均。
    dates = sorted(all_dates)
    curves: dict[str, dict[str, float]] = {}
    for sim in per_symbol:
        curves[sim["label"]] = {p["x"]: p["y"] for p in sim["nav_points"]}
    current: dict[str, float | None] = {sim["label"]: None for sim in per_symbol}
    portfolio_points: list[dict] = []
    for date in dates:
        values: list[float] = []
        for sim in per_symbol:
            value = curves[sim["label"]].get(date)
            if value is not None:
                current[sim["label"]] = value
            if current[sim["label"]] is not None:
                values.append(current[sim["label"]])
        if values:
            portfolio_points.append({"x": date, "y": sum(values) / len(values)})

    nav_last = portfolio_points[-1]["y"] if portfolio_points else 1.0
    total_return_pct = (nav_last - 1.0) * 100.0
    trading_days = len(portfolio_points)
    annualized_pct: float | None = None
    if trading_days > 1 and nav_last > 0:
        annualized_pct = (nav_last ** (252.0 / trading_days) - 1.0) * 100.0
    max_dd_pct = _max_drawdown_pct(portfolio_points)

    trade_count = sum(sim["trade_count"] for sim in per_symbol)
    wins = sum(sim["wins"] for sim in per_symbol)
    win_rate = (wins / trade_count * 100.0) if trade_count > 0 else None
    total_fees = sum(sim["fees_total"] for sim in per_symbol)
    total_slippage = sum(sim["slippage_total"] for sim in per_symbol)

    if trade_count == 0:
        gaps.append("回放期内没有已平仓完整交易，逐笔胜率暂不可计算（不补 0）")
    for sim in per_symbol:
        if sim["last_weight"] != 0:
            gaps.append(f"{sim['label']}：回放结束时仍持仓，未计入逐笔胜率")

    metrics = [
        _metric("参与标的数", str(len(eligible))),
        # fmt_percent 已经带 %，metric 的 unit 不要再给 "%"（否则前端显示成 "-5.14%%"）
        _metric("总收益率", service.fmt_percent(total_return_pct),
                tone="up" if total_return_pct > 0 else ("down" if total_return_pct < 0 else "flat")),
        _metric("年化收益率", service.fmt_percent(annualized_pct)),
        _metric("最大回撤", service.fmt_percent(max_dd_pct), tone="down"),
        _metric("交易次数（已平仓）", str(trade_count)),
        _metric("逐笔胜率", f"{win_rate:.1f}%" if win_rate is not None else "—"),
        _metric("费用合计（佣金+印花税）", f"{total_fees:.6f}"),
        _metric("滑点成本合计", f"{total_slippage:.6f}"),
    ]
    evidence = [
        f"等权合成 {len(eligible)} 只标的，每只独立从净值 1.0 开始，按日期并集前向填充后算术平均。",
        "换手费用由 core.成本口径_v1.fees() 按成交名义本金与买卖侧计算，"
        f"滑点 {cost_model.slippage_bps:g}bps、佣金 {cost_model.commission_bps:g}bps、"
        f"印花税 {cost_model.stamp_duty_bps:g}bps（卖出侧）；未在本模块硬编码费率。",
        "权重由 breakout 在线策略的目标波动率截断给出；仅研究回放，不构成投资建议。",
    ]
    for sim in per_symbol:
        evidence.append(
            f"{sim['label']}：{sim['trade_count']} 笔已平仓，"
            f"费用 {sim['fees_total']:.6f}，滑点 {sim['slippage_total']:.6f}"
        )

    return build_result(
        meta,
        status="ok",
        target={"market": None, "symbol": None, "name": "等权组合"},
        as_of=as_of,
        direction=None,
        headline=f"等权组合回放：总收益 {total_return_pct:.2f}%，最大回撤 {max_dd_pct:.2f}%，"
                 f"{trade_count} 笔已平仓交易",
        position_hint=None,
        metrics=metrics,
        evidence=evidence,
        series=[{"label": "等权净值", "points": portfolio_points}],
        gaps=gaps,
        compute={
            "engine": "core.在线策略_v1(breakout);core.成本口径_v1.fees",
            "cost_model": f"commission={cost_model.commission_bps:g}bps,"
                          f"slippage={cost_model.slippage_bps:g}bps,"
                          f"stamp={cost_model.stamp_duty_bps:g}bps",
        },
    )


def evaluate_client_example(
    meta: Mapping[str, Any],
    *,
    target: Mapping[str, Any] | None = None,
    as_of: str | None = None,
) -> dict:
    """client 模式策略：后端只登记元数据，求值明确不可用。"""

    return unavailable_result(
        meta,
        "该策略为前端示例适配器，服务端不提供求值；请在前端按注册表参数计算",
        target=target,
        as_of=as_of,
        engine="client:frontend",
    )


def timed_evaluate(callable_):
    """给求值器包一层 elapsed_ms；异常由调用方捕获并转 error 信封。"""

    start = time.perf_counter()
    result = callable_()
    elapsed = int((time.perf_counter() - start) * 1000)
    if isinstance(result, dict):
        compute = dict(result.get("compute") or {})
        compute["elapsed_ms"] = elapsed
        result["compute"] = compute
    return result
