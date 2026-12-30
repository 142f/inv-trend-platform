"""组合风险视图：持仓三态 + 快照行情估值 + 行业聚类 + 回撤。

与 ``positions_view`` 同一原则：

* ``positions.status != "ok"``（含 ``empty``/``unavailable``）时整体降级，
  reason 原样透传，**绝不用 0 假装存在持仓**；
* 快照缺最新价时回退成本价并写 gap，而不是留空或编造价格；
* 行业/板块字段当前全为 ``null`` 时统一归「未分类」并写 gap，**不编行业**；
* 没有历史净值时回撤返回 ``unavailable``，不猜峰值/回撤。

纯计算，无 IO：持仓文件读取在 ``positions_snapshot``，行情行由端点传入。
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from inv_trend.webapi import service

__all__ = ["portfolio_view"]


def _finite_number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None


def _quote_index(quote_rows: Sequence[Mapping[str, Any]]) -> dict[tuple[str, str], dict]:
    index: dict[tuple[str, str], dict] = {}
    for row in quote_rows or []:
        market, symbol = service.canonical_symbol(row.get("market"), row.get("symbol"))
        index[(market, symbol)] = dict(row)
    return index


def _latest_price(quote: Mapping[str, Any] | None) -> tuple[float | None, str | None]:
    """优先快照最新价；兼容 close/last_price/price 三种字段名。"""

    if not quote:
        return None, None
    for key in ("close", "last_price", "price"):
        value = _finite_number(quote.get(key))
        if value is not None and value > 0:
            return value, key
    return None, None


def _drawdown(equity_history: Any) -> dict:
    """净值历史 → 当前回撤；任何缺失/非法都显式 unavailable。"""

    if not isinstance(equity_history, (list, tuple)) or not equity_history:
        return {
            "status": "unavailable",
            "current_pct": None,
            "peak": None,
            "reason": "持仓快照未提供 equity_history 净值序列，无法计算回撤（不猜测）",
        }
    values = [_finite_number(v) for v in equity_history]
    values = [v for v in values if v is not None and v > 0]
    if len(values) < 2:
        return {
            "status": "unavailable",
            "current_pct": None,
            "peak": None,
            "reason": "净值历史有效点数不足 2 个，无法计算回撤",
        }
    peak = max(values)
    last = values[-1]
    current_pct = (last / peak - 1.0) * 100.0 if peak > 0 else None
    return {
        "status": "ok",
        "current_pct": round(current_pct, 4) if current_pct is not None else None,
        "peak": round(peak, 6),
        "reason": None,
    }


def portfolio_view(positions: Mapping[str, Any], quote_rows: Sequence[Mapping[str, Any]]) -> dict:
    """把 ``positions_snapshot()`` 三态结果与快照行情合成组合视图。"""

    status = str(positions.get("status") or "unavailable")
    gaps: list[str] = list(positions.get("gaps") or [])

    if status != "ok":
        # empty 保持 empty；unavailable 透传原因。此时不输出任何持仓行/集中度数字。
        return {
            "status": status,
            "reason": positions.get("reason"),
            "as_of": positions.get("generated_at"),
            "totals": {
                "count": 0,
                "notional": 0.0,
                "market_value": 0.0,
                "unrealized_pnl": 0.0,
                "pnl_pct": None,
                "largest_weight": None,
                "hhi": None,
            },
            "rows": [],
            "clusters": [],
            "drawdown": {
                "status": "unavailable",
                "current_pct": None,
                "peak": None,
                "reason": "持仓台账不可用，组合回撤无法计算",
            },
            "gaps": gaps,
        }

    quotes = _quote_index(quote_rows)
    raw_positions = positions.get("positions") or []

    rows: list[dict] = []
    cost_notional = 0.0
    total_market_value = 0.0
    total_unrealized = 0.0
    industry_missing = False
    cluster_map: dict[str, dict] = {}

    for item in raw_positions:
        market = str(item.get("market") or "")
        symbol = str(item.get("symbol") or "")
        key_market, key_symbol = service.canonical_symbol(market, symbol)
        quote = quotes.get((key_market, key_symbol))

        qty = _finite_number(item.get("qty")) or 0.0
        avg_price = _finite_number(item.get("avg_price"))
        if avg_price is None or avg_price <= 0:
            avg_price = 0.0

        last_price, price_key = _latest_price(quote)
        price_source = "snapshot" if last_price is not None else "cost_fallback"
        if last_price is None:
            last_price = avg_price
            if avg_price > 0:
                gaps.append(
                    f"{key_market}:{key_symbol} 快照无有效最新价，市值按成本价 {avg_price:.4f} 估值"
                )
            else:
                gaps.append(f"{key_market}:{key_symbol} 无最新价且无成本价，市值无法计算")

        market_value = qty * last_price
        cost_value = qty * avg_price
        unrealized = (last_price - avg_price) * qty if avg_price > 0 else None
        pnl_pct = (last_price / avg_price - 1.0) * 100.0 if avg_price > 0 and last_price else None

        stop = _finite_number(item.get("stop"))
        stop_distance_pct: float | None = None
        if stop is not None and last_price > 0 and stop > 0:
            stop_distance_pct = (last_price - stop) / last_price * 100.0

        industry = None
        name = None
        if quote:
            industry = quote.get("industry")
            name = quote.get("name")
        if industry is None or str(industry).strip() == "":
            industry = "未分类"
            industry_missing = True

        cluster = str(industry)
        cluster_entry = cluster_map.setdefault(cluster, {
            "name": cluster, "weight": 0.0, "count": 0, "symbols": [],
        })
        cluster_entry["count"] += 1
        if symbol and symbol not in cluster_entry["symbols"]:
            cluster_entry["symbols"].append(symbol)

        rows.append({
            "market": key_market,
            "symbol": key_symbol,
            "name": name,
            "qty": qty,
            "avg_price": avg_price,
            "last_price": last_price if price_source == "snapshot" else last_price,
            "price_source": price_source,
            "market_value": market_value,
            "weight": None,  # 汇总后回填百分比
            "unrealized_pnl": unrealized,
            "pnl_pct": pnl_pct,
            "stop": stop,
            "stop_distance_pct": stop_distance_pct,
            "cluster": cluster,
        })

        cost_notional += cost_value
        total_market_value += market_value
        if unrealized is not None:
            total_unrealized += unrealized
        cluster_entry["weight"] += market_value

    # 权重（百分比）与 HHI（小数平方和）。
    hhi: float | None = None
    largest_weight: float | None = None
    if total_market_value > 0:
        hhi = 0.0
        for row in rows:
            weight_pct = row["market_value"] / total_market_value * 100.0
            row["weight"] = weight_pct
            hhi += (weight_pct / 100.0) ** 2
            if largest_weight is None or weight_pct > largest_weight:
                largest_weight = weight_pct
        for cluster in cluster_map.values():
            cluster["weight"] = cluster["weight"] / total_market_value * 100.0
    else:
        gaps.append("持仓总市值为 0 或无法计算，权重与集中度不可用")

    if industry_missing:
        gaps.append("快照行业/板块字段缺失：全部持仓归入「未分类」，未编造行业")

    clusters = sorted(
        (
            {
                "name": entry["name"],
                "weight": round(entry["weight"], 4),
                "count": entry["count"],
                "symbols": entry["symbols"],
            }
            for entry in cluster_map.values()
        ),
        key=lambda item: item["weight"],
        reverse=True,
    )

    pnl_pct_total = (total_unrealized / cost_notional * 100.0) if cost_notional > 0 else None
    drawdown = _drawdown(positions.get("equity_history"))
    if drawdown["status"] != "ok":
        gaps.append(drawdown["reason"])

    as_of = None
    for row in quote_rows or []:
        as_of = row.get("as_of")
        if as_of:
            break

    return {
        "status": "ok",
        "reason": None,
        "as_of": as_of or positions.get("generated_at"),
        "totals": {
            "count": len(rows),
            "notional": cost_notional,
            "market_value": total_market_value,
            "unrealized_pnl": total_unrealized,
            "pnl_pct": pnl_pct_total,
            "largest_weight": largest_weight,
            "hhi": hhi,
        },
        "rows": rows,
        "clusters": clusters,
        "drawdown": drawdown,
        "gaps": gaps,
    }
