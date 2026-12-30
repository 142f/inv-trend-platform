"""Read-only portfolio exposure / concentration view.

``portfolio_view`` turns a list of held positions (the same plain dict
structure consumed by ``allocate_portfolio``) plus the latest snapshot rows
into one dashboard payload: directional exposure, per-cluster and top-symbol
concentration, HHI, drawdown and Chinese readable warnings.

It is a pure function: no I/O, no global state, no imports from the position
ledger application module.  All ratio fields are fractions of equity
(``0.10`` means 10%); percent strings are only produced inside ``warnings``.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from inv_trend.core.math_utils import finite_float

from .组合风控 import DEFAULT_DRAWDOWN_LIMIT_PCT

SCHEMA_VERSION = 1

# 仅用于“可读预警”的展示阈值；硬上限（6% 簇 1N 风险、1.0x 簇杠杆、2.0x 总杠杆）
# 在 allocate_portfolio 中执行，这里不重复裁剪。
WARN_CLUSTER_WEIGHT_PCT = 0.30
WARN_SYMBOL_WEIGHT_PCT = 0.10
WARN_CLUSTER_RISK_PCT = 0.06
WARN_GROSS_LEVERAGE = 2.0

_UNCLASSIFIED = "未分类"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return finite_float(value)


def _latest_prices(rows: Iterable[Mapping[str, Any]]) -> dict[str, float]:
    """Symbol -> latest usable price (adjusted close preferred, same basis as allocator)."""

    prices: dict[str, float] = {}
    for row in rows or []:
        if not isinstance(row, Mapping):
            continue
        symbol = str(row.get("symbol") or "")
        price = _number(row.get("adjusted_close"))
        if price is None:
            price = _number(row.get("close"))
        if symbol and price is not None and price > 0:
            prices[symbol] = price
    return prices


def _side_of(item: Mapping[str, Any], qty: float) -> str:
    side = item.get("side")
    if side in ("long", "short"):
        return str(side)
    return "short" if qty < 0 else "long"


def _round(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def portfolio_view(
    positions: Iterable[Mapping[str, Any]],
    rows: Iterable[Mapping[str, Any]],
    *,
    equity: float,
    clusters: Mapping[str, str] | None = None,
    equity_curve: Any = None,
) -> dict[str, Any]:
    """Build the one-screen portfolio view.

    Parameters
    ----------
    positions:
        Held positions ``{symbol, side, qty, price, stop, cluster}``; signed
        ``qty`` is accepted (negative = short).
    rows:
        Latest snapshot rows used only to fetch current prices for
        ``unrealized_pnl``; ``adjusted_close`` preferred over ``close``.
    equity:
        Current account equity; all weights/exposures are normalized by it.
    clusters:
        Optional ``{symbol: cluster}`` map; a position's own ``cluster`` wins.
    equity_curve:
        Optional equity series (list of numbers) or
        ``{"values": [...], "limit_pct": -0.10}``.  When absent the drawdown
        block reports ``None`` current/peak/trough and ``breached=False``.

    Returns
    -------
    dict
        ``schema_version``, ``equity``, ``gross_leverage``, ``net_leverage``,
        ``exposure``, ``positions``, ``concentration``, ``drawdown``,
        ``warnings``.
    """

    equity_value = _number(equity) or 0.0
    cluster_map = clusters if isinstance(clusters, Mapping) else {}
    prices = _latest_prices(rows)

    view_positions: list[dict[str, Any]] = []
    long_notional = 0.0
    short_notional = 0.0
    total_risk = 0.0
    cluster_agg: dict[str, dict[str, float]] = {}
    symbol_agg: dict[str, dict[str, Any]] = {}
    warnings: list[str] = []

    for raw in positions or []:
        if not isinstance(raw, Mapping):
            continue
        symbol = str(raw.get("symbol") or "")
        qty_raw = _number(raw.get("qty"))
        price = _number(raw.get("price"))
        if qty_raw is None or qty_raw == 0 or price is None or price <= 0:
            continue

        side = _side_of(raw, qty_raw)
        qty = abs(qty_raw)
        notional = qty * price
        stop = _number(raw.get("stop"))
        risk_amount = (
            qty * abs(price - stop) if stop is not None else None
        )
        if risk_amount is not None:
            total_risk += risk_amount

        cluster = raw.get("cluster")
        if cluster is None or cluster == "":
            cluster = cluster_map.get(symbol)
        cluster = str(cluster) if cluster not in (None, "") else None
        cluster_key = cluster or _UNCLASSIFIED

        current_price = prices.get(symbol)
        unrealized_pnl: float | None = None
        if current_price is not None and current_price > 0:
            if side == "long":
                unrealized_pnl = qty * (current_price - price)
            else:
                unrealized_pnl = qty * (price - current_price)
        else:
            warnings.append(f"标的「{symbol}」缺少最新价，浮动盈亏未计算")

        weight = notional / equity_value if equity_value > 0 else 0.0
        if side == "long":
            long_notional += notional
        else:
            short_notional += notional

        bucket = cluster_agg.setdefault(
            cluster_key, {"notional": 0.0, "risk_amount": 0.0, "positions": 0.0}
        )
        bucket["notional"] += notional
        if risk_amount is not None:
            bucket["risk_amount"] += risk_amount
        bucket["positions"] += 1.0

        symbol_bucket = symbol_agg.setdefault(
            symbol, {"notional": 0.0, "risk_amount": 0.0, "cluster": cluster_key}
        )
        symbol_bucket["notional"] += notional
        if risk_amount is not None:
            symbol_bucket["risk_amount"] += risk_amount

        view_positions.append({
            "symbol": symbol,
            "side": side,
            "weight": round(weight, 6),
            "notional": round(notional, 2),
            "risk_amount": _round(risk_amount),
            "cluster": cluster,
            "unrealized_pnl": _round(unrealized_pnl),
            "entry_price": round(price, 4),
        })

    def _weight(notional: float) -> float:
        return notional / equity_value if equity_value > 0 else 0.0

    gross_leverage = _weight(long_notional + short_notional)
    net_leverage = _weight(long_notional - short_notional)
    exposure = {
        "long": round(_weight(long_notional), 6),
        "short": round(_weight(short_notional), 6),
    }

    by_cluster: list[dict[str, Any]] = []
    for cluster_key, bucket in sorted(
        cluster_agg.items(), key=lambda item: -item[1]["notional"]
    ):
        weight = _weight(bucket["notional"])
        risk_pct = (
            bucket["risk_amount"] / equity_value if equity_value > 0 else 0.0
        )
        by_cluster.append({
            "cluster": cluster_key,
            "positions": int(bucket["positions"]),
            "notional": round(bucket["notional"], 2),
            "weight": round(weight, 6),
            "risk_amount": round(bucket["risk_amount"], 2),
            "risk_pct": round(risk_pct, 6),
        })

    by_symbol_top5: list[dict[str, Any]] = []
    for symbol, bucket in sorted(
        symbol_agg.items(), key=lambda item: -item[1]["notional"]
    )[:5]:
        by_symbol_top5.append({
            "symbol": symbol,
            "cluster": bucket["cluster"],
            "notional": round(bucket["notional"], 2),
            "weight": round(_weight(bucket["notional"]), 6),
        })

    # HHI 用标的名义权重平方和（多空都按绝对名义计）。
    hhi = sum(
        (_weight(bucket["notional"])) ** 2
        for bucket in symbol_agg.values()
    )
    hhi = round(hhi, 6)

    # 可读预警（严格大于阈值；等于阈值不预警，与回撤临界语义一致）。
    for item in by_cluster:
        if item["weight"] > WARN_CLUSTER_WEIGHT_PCT:
            warnings.append(
                f"单簇「{item['cluster']}」名义权重 {item['weight']:.1%}，"
                f"超过 {WARN_CLUSTER_WEIGHT_PCT:.0%} 集中度预警线"
            )
        if item["risk_pct"] > WARN_CLUSTER_RISK_PCT:
            warnings.append(
                f"簇「{item['cluster']}」1N 风险占权益 {item['risk_pct']:.1%}，"
                f"超过 {WARN_CLUSTER_RISK_PCT:.0%} 上限"
            )
    for item in by_symbol_top5:
        if item["weight"] > WARN_SYMBOL_WEIGHT_PCT:
            warnings.append(
                f"单标的「{item['symbol']}」名义权重 {item['weight']:.1%}，"
                f"超过 {WARN_SYMBOL_WEIGHT_PCT:.0%} 预警线"
            )
    if gross_leverage > WARN_GROSS_LEVERAGE:
        warnings.append(
            f"组合总杠杆 {gross_leverage:.2f}x 超过 {WARN_GROSS_LEVERAGE:.1f}x 上限"
        )

    # 回撤：净值序列或 {"values": [...], "limit_pct": ...}。
    drawdown: dict[str, Any] = {
        "current_pct": None,
        "peak": None,
        "trough": None,
        "limit_pct": DEFAULT_DRAWDOWN_LIMIT_PCT,
        "breached": False,
    }
    curve: Any = equity_curve
    if isinstance(equity_curve, Mapping):
        curve = equity_curve.get("values")
        if curve is None:
            curve = equity_curve.get("equity_curve")
        limit = _number(equity_curve.get("limit_pct"))
        if limit is not None:
            drawdown["limit_pct"] = limit
    if curve is not None:
        values = [
            value for value in (_number(v) for v in curve)
            if value is not None and value > 0
        ]
        if values:
            peak = max(values)
            trough = min(values)
            current_pct = (values[-1] - peak) / peak
            drawdown["peak"] = round(peak, 2)
            drawdown["trough"] = round(trough, 2)
            drawdown["current_pct"] = round(current_pct, 6)
            drawdown["breached"] = current_pct < drawdown["limit_pct"]
            if drawdown["breached"]:
                warnings.append(
                    f"当前回撤 {current_pct:.1%} 已超过熔断阈值 "
                    f"{drawdown['limit_pct']:.1%}，新开仓应暂停"
                )
            elif current_pct == drawdown["limit_pct"]:
                warnings.append(
                    f"当前回撤 {current_pct:.1%} 恰好触及熔断阈值 "
                    f"{drawdown['limit_pct']:.1%}（临界，未超过）"
                )

    return {
        "schema_version": SCHEMA_VERSION,
        "equity": round(equity_value, 2),
        "gross_leverage": round(gross_leverage, 6),
        "net_leverage": round(net_leverage, 6),
        "exposure": exposure,
        "positions": view_positions,
        "concentration": {
            "by_cluster": by_cluster,
            "by_symbol_top5": by_symbol_top5,
            "hhi": hhi,
        },
        "drawdown": drawdown,
        "warnings": warnings,
    }
