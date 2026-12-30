"""Portfolio allocation and risk caps for the investment decision desk.

The desk derives one risk-budgeted quantity per symbol.  Real trading cannot take
every triggered symbol at full size: concurrent 1N risk, direction concentration
and gross leverage all have hard caps in the canonical strategy rules.  This
module converts the per-symbol suggestions into one executable plan by spending
the risk budget in a deterministic priority order and trimming (or skipping)
anything that would breach a cap.

It is a pure function over the snapshot rows so the panel and the tests share the
same numbers; no I/O, no global state.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from inv_trend.core.math_utils import finite_float

DEFAULT_CAPS: dict[str, float] = {
    "max_total_1n_risk_pct": 0.12,
    "max_direction_1n_risk_pct": 0.08,
    "max_total_leverage": 2.0,
    "max_direction_leverage": 1.5,
}

# 行业/主题簇 cap 仅在调用方显式传入 clusters 或 existing 时生效，
# 以保证不传新参数时 caps 与旧实现逐字段一致。
DEFAULT_CLUSTER_CAPS: dict[str, float] = {
    "max_cluster_1n_risk_pct": 0.06,
    "max_cluster_leverage": 1.0,
}

# 回撤熔断默认阈值（负数比例，-0.10 表示回撤 10%）。
# 语义：只有“严格超过”阈值（current_pct < limit_pct，更负）才熔断；
# 恰好等于阈值属于临界未超过，不阻断新开仓，只在结果中标记 at_limit。
DEFAULT_DRAWDOWN_LIMIT_PCT = -0.10

_GRADE_RANK = {"A": 0, "B": 1}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _number(value: Any) -> float | None:
    # 只有真正的数字类型才参与风控计算；finiteness 复用 core.math_utils.finite_float。
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return finite_float(value)


def _direction(row: Mapping[str, Any]) -> str | None:
    direction = _mapping(_mapping(row.get("decision")).get("rating")).get("direction")
    return direction if direction in ("long", "short") else None


def _grade(row: Mapping[str, Any]) -> str:
    grade = _mapping(_mapping(row.get("decision")).get("rating")).get("grade")
    return str(grade) if grade else "NONE"


def _triggered_distance(row: Mapping[str, Any], side: str) -> tuple[bool, float | None]:
    """Return (triggered, smallest absolute distance) for the row's own side."""

    entries = [
        item for item in _mapping(row.get("decision")).get("breakouts") or []
        if isinstance(item, Mapping) and item.get("direction") == side
    ]
    triggered = any(bool(item.get("triggered")) for item in entries)
    distances = [
        abs(float(item["distance_pct"]))
        for item in entries
        if _number(item.get("distance_pct")) is not None
    ]
    return triggered, (min(distances) if distances else None)


def _priority(row: Mapping[str, Any], side: str) -> tuple:
    """Sort key: strongest, most liquid, closest setup first, then symbol."""

    decision = _mapping(row.get("decision"))
    rating = _mapping(decision.get("rating"))
    triggered, distance = _triggered_distance(row, side)
    return (
        _GRADE_RANK.get(_grade(row), 2),
        0 if triggered else 1,
        -(_number(rating.get("score")) or 0.0),
        -(_number(row.get("adx")) or 0.0),
        -(_number(row.get("relative_volume")) or 0.0),
        distance if distance is not None else 1e9,
        str(row.get("symbol") or ""),
    )


def _empty_summary(equity: float, risk_pct: float, stop_n: float, caps: Mapping[str, float]) -> dict:
    return {
        "schema_version": 1,
        "equity": equity,
        "risk_pct": risk_pct,
        "stop_n": stop_n,
        "caps": dict(caps),
        "totals": {
            "positions": 0, "notional": 0.0, "risk_amount": 0.0, "risk_pct": 0.0,
            "leverage": 0.0,
            "long": {"positions": 0, "notional": 0.0, "risk_amount": 0.0, "risk_pct": 0.0},
            "short": {"positions": 0, "notional": 0.0, "risk_amount": 0.0, "risk_pct": 0.0},
        },
        "caps_hit": [],
        "allocations": [],
        "skipped": [],
        "excluded": [],
    }


def _cluster_of(symbol: str, clusters: Any) -> str | None:
    """Return the configured cluster of a symbol, or None when unknown."""

    if not isinstance(clusters, Mapping):
        return None
    value = clusters.get(symbol)
    if value is None or value == "":
        return None
    return str(value)


def _normalize_existing(
    existing: Iterable[Mapping[str, Any]] | None,
    clusters: Mapping[str, str] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Validate and normalize held positions.

    Each item: ``{symbol, side, qty, price, stop, cluster}``.  ``qty`` may be
    signed (negative = short); the absolute quantity is used for risk and
    notional.  Positions without a valid qty/price are ignored and reported in
    ``existing_ignored`` rather than silently corrupting the budget.
    """

    cluster_map = clusters if isinstance(clusters, Mapping) else {}
    items: list[dict[str, Any]] = []
    ignored: list[dict[str, str]] = []
    for raw in existing or []:
        if not isinstance(raw, Mapping):
            ignored.append({"symbol": "", "reason": "持仓项不是字典"})
            continue
        symbol = str(raw.get("symbol") or "")
        qty_raw = _number(raw.get("qty"))
        price = _number(raw.get("price"))
        if qty_raw is None or qty_raw == 0 or price is None or price <= 0:
            ignored.append({"symbol": symbol, "reason": "缺少有效 qty/price"})
            continue
        side = raw.get("side")
        if side not in ("long", "short"):
            side = "short" if qty_raw < 0 else "long"
        qty = abs(qty_raw)
        stop = _number(raw.get("stop"))
        risk_per_share = abs(price - stop) if stop is not None else 0.0
        cluster = raw.get("cluster")
        if cluster is None or cluster == "":
            cluster = cluster_map.get(symbol)
        cluster = str(cluster) if cluster not in (None, "") else None
        items.append({
            "symbol": symbol,
            "side": side,
            "qty": qty,
            "price": price,
            "stop": stop,
            "risk_per_share": risk_per_share,
            "risk_amount": qty * risk_per_share,
            "notional": qty * price,
            "cluster": cluster,
        })
    return items, ignored


def _aggregate_existing(items: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate held positions by direction and cluster (raw, unrounded)."""

    def _bucket() -> dict[str, float]:
        return {"positions": 0, "notional": 0.0, "risk_amount": 0.0}

    long_bucket = _bucket()
    short_bucket = _bucket()
    by_cluster: dict[str, dict[str, float]] = {}
    total_notional = 0.0
    total_risk = 0.0
    for item in items:
        bucket = long_bucket if item["side"] == "long" else short_bucket
        bucket["positions"] += 1
        bucket["notional"] += item["notional"]
        bucket["risk_amount"] += item["risk_amount"]
        total_notional += item["notional"]
        total_risk += item["risk_amount"]
        key = item["cluster"] or "未分类"
        cluster_bucket = by_cluster.setdefault(
            key, {"positions": 0, "notional": 0.0, "risk_amount": 0.0}
        )
        cluster_bucket["positions"] += 1
        cluster_bucket["notional"] += item["notional"]
        cluster_bucket["risk_amount"] += item["risk_amount"]
    return {
        "positions": len(items),
        "notional": total_notional,
        "risk_amount": total_risk,
        "long": long_bucket,
        "short": short_bucket,
        "by_cluster_raw": by_cluster,
    }


def _resolve_drawdown(
    drawdown: Any, caps: Mapping[str, float]
) -> dict[str, Any] | None:
    """Normalize the drawdown input.

    Accepted forms:

    * ``{"current_pct": -0.12, "limit_pct": -0.10}`` (fractions, negative);
    * ``{"equity_curve": [..], "limit_pct": -0.10}`` / ``{"equity": [...]}``;
    * a bare equity sequence (limit falls back to ``max_drawdown_pct`` cap or
      :data:`DEFAULT_DRAWDOWN_LIMIT_PCT`).

    ``breached`` uses a strict comparison: ``current_pct < limit_pct``, so the
    exact limit value is the critical boundary and does not trigger the fuse.
    """

    if drawdown is None:
        return None

    current_pct: float | None = None
    limit_pct: float | None = None
    curve: Any = None
    if isinstance(drawdown, Mapping):
        current_pct = _number(drawdown.get("current_pct"))
        limit_pct = _number(drawdown.get("limit_pct"))
        curve = drawdown.get("equity_curve")
        if curve is None:
            curve = drawdown.get("equity")
    elif isinstance(drawdown, (list, tuple)):
        curve = drawdown

    peak = trough = None
    if curve is not None:
        values = [
            value for value in (_number(v) for v in curve)
            if value is not None and value > 0
        ]
        if values:
            peak = max(values)
            trough = min(values)
            if current_pct is None and peak > 0:
                current_pct = (values[-1] - peak) / peak

    if limit_pct is None:
        limit_pct = _number(caps.get("max_drawdown_pct"))
    if limit_pct is None:
        limit_pct = DEFAULT_DRAWDOWN_LIMIT_PCT

    if current_pct is not None:
        current_pct = round(current_pct, 6)
    if peak is not None:
        peak = round(peak, 2)
    if trough is not None:
        trough = round(trough, 2)

    breached = current_pct is not None and current_pct < limit_pct
    at_limit = current_pct is not None and current_pct == limit_pct
    return {
        "current_pct": current_pct,
        "limit_pct": limit_pct,
        "peak": peak,
        "trough": trough,
        "breached": breached,
        "at_limit": at_limit,
    }


def _finalize_existing(totals: dict[str, Any], agg: dict[str, Any],
                       equity: float) -> None:
    """Round and attach the ``existing_*`` totals (equity-guarded)."""

    def pct(value: float) -> float:
        return round(value / equity * 100.0, 3) if equity > 0 else 0.0

    def leverage(value: float) -> float:
        return round(value / equity, 3) if equity > 0 else 0.0

    totals["existing_positions"] = agg["positions"]
    totals["existing_notional"] = round(agg["notional"], 2)
    totals["existing_risk_amount"] = round(agg["risk_amount"], 2)
    totals["existing_risk_pct"] = pct(agg["risk_amount"])
    totals["existing_leverage"] = leverage(agg["notional"])

    for side in ("long", "short"):
        bucket = agg[side]
        totals[f"existing_{side}"] = {
            "positions": bucket["positions"],
            "notional": round(bucket["notional"], 2),
            "risk_amount": round(bucket["risk_amount"], 2),
            "risk_pct": pct(bucket["risk_amount"]),
            "leverage": leverage(bucket["notional"]),
        }

    by_cluster: dict[str, dict[str, Any]] = {}
    for cluster, bucket in agg["by_cluster_raw"].items():
        by_cluster[cluster] = {
            "positions": bucket["positions"],
            "notional": round(bucket["notional"], 2),
            "risk_amount": round(bucket["risk_amount"], 2),
            "risk_pct": pct(bucket["risk_amount"]),
            "leverage": leverage(bucket["notional"]),
        }
    totals["existing_by_cluster"] = by_cluster


def _attach_drawdown(totals: dict[str, Any], state: dict[str, Any]) -> None:
    totals["drawdown_blocked"] = bool(state["breached"])
    totals["drawdown"] = {
        "current_pct": state["current_pct"],
        "limit_pct": state["limit_pct"],
        "peak": state["peak"],
        "trough": state["trough"],
        "breached": state["breached"],
        "at_limit": state["at_limit"],
    }


def allocate_portfolio(
    rows: Iterable[Mapping[str, Any]],
    *,
    equity: float,
    risk_pct: float,
    stop_n: float,
    caps: Mapping[str, float] | None = None,
    existing: Iterable[Mapping[str, Any]] | None = None,
    clusters: Mapping[str, str] | None = None,
    drawdown: Any = None,
) -> dict:
    """Spend the risk budget across triggered rows and return the executable plan.

    可选扩展（不传时与旧实现逐字段一致）：

    * ``existing``：既有持仓 ``{symbol, side, qty, price, stop, cluster}``，
      先占用总/方向风险与杠杆预算，并产出 ``existing_*`` 分解；
    * ``clusters``：``{symbol: cluster}`` 行业/主题映射，启用单簇风险与杠杆 cap；
    * ``drawdown``：``{current_pct, limit_pct}``（负数比例）、含 ``equity_curve``
      的字典或净值序列；严格超过阈值时所有新信号跳过并置
      ``totals.drawdown_blocked = True``。
    """

    use_existing = existing is not None
    use_clusters = clusters is not None
    use_drawdown = drawdown is not None
    cluster_active = use_clusters or use_existing

    resolved_caps = {**DEFAULT_CAPS}
    for key in DEFAULT_CAPS:
        value = _number((caps or {}).get(key))
        if value is not None and value > 0:
            resolved_caps[key] = value
    if cluster_active:
        for key, default in DEFAULT_CLUSTER_CAPS.items():
            value = _number((caps or {}).get(key))
            resolved_caps[key] = value if (value is not None and value > 0) else default

    dd_state = _resolve_drawdown(drawdown, resolved_caps) if use_drawdown else None

    summary = _empty_summary(float(equity or 0.0), risk_pct, stop_n, resolved_caps)
    totals = summary["totals"]
    caps_hit: list[dict[str, Any]] = summary["caps_hit"]

    # 既有持仓先占用预算；簇占用从持仓初始化，新信号在剩余额度内分配。
    existing_items: list[dict[str, Any]] = []
    existing_agg: dict[str, Any] | None = None
    existing_symbol_cluster: dict[str, str] = {}
    cluster_used: dict[str, dict[str, float]] = {}
    if use_existing:
        existing_items, existing_ignored = _normalize_existing(existing, clusters)
        if existing_ignored:
            summary["existing_ignored"] = existing_ignored
        existing_agg = _aggregate_existing(existing_items)
        for item in existing_items:
            if item["cluster"] is not None:
                existing_symbol_cluster[item["symbol"]] = item["cluster"]
        for cluster, bucket in existing_agg["by_cluster_raw"].items():
            cluster_used[cluster] = {
                "risk": bucket["risk_amount"],
                "notional": bucket["notional"],
                "positions": float(bucket["positions"]),
            }
        # 先把既有持仓计入总/方向风险与名义，剩余额度才是新信号可用部分。
        totals["notional"] += existing_agg["notional"]
        totals["risk_amount"] += existing_agg["risk_amount"]
        for side in ("long", "short"):
            totals[side]["notional"] += existing_agg[side]["notional"]
            totals[side]["risk_amount"] += existing_agg[side]["risk_amount"]

    if equity is None or equity <= 0:
        if use_existing and existing_agg is not None:
            _finalize_existing(totals, existing_agg, float(equity or 0.0))
        if use_drawdown and dd_state is not None:
            _attach_drawdown(totals, dd_state)
        return summary

    max_total_risk = equity * resolved_caps["max_total_1n_risk_pct"]
    max_side_risk = {
        side: equity * resolved_caps["max_direction_1n_risk_pct"] for side in ("long", "short")
    }
    max_total_notional = equity * resolved_caps["max_total_leverage"]
    max_side_notional = {
        side: equity * resolved_caps["max_direction_leverage"] for side in ("long", "short")
    }
    max_cluster_risk = (
        equity * resolved_caps["max_cluster_1n_risk_pct"] if cluster_active else None
    )
    max_cluster_notional = (
        equity * resolved_caps["max_cluster_leverage"] if cluster_active else None
    )

    # 既有持仓自身已超上限时不自动减仓，但必须留痕：新信号会因剩余额度为负被挡，
    # 这里把“存量超限”作为独立证据写进 caps_hit。
    if use_existing and existing_agg is not None:
        if existing_agg["risk_amount"] > max_total_risk:
            caps_hit.append({
                "cap": "risk_or_leverage", "source": "existing",
                "metric": "total_risk",
                "detail": "既有持仓总风险已超过上限，新开仓额度为 0",
                "current_pct": round(existing_agg["risk_amount"] / equity * 100.0, 3),
                "limit_pct": round(resolved_caps["max_total_1n_risk_pct"] * 100.0, 3),
            })
        if existing_agg["notional"] > max_total_notional:
            caps_hit.append({
                "cap": "risk_or_leverage", "source": "existing",
                "metric": "total_leverage",
                "detail": "既有持仓总杠杆已超过上限，新开仓额度为 0",
                "current_leverage": round(existing_agg["notional"] / equity, 3),
                "limit_leverage": resolved_caps["max_total_leverage"],
            })
        for side in ("long", "short"):
            bucket = existing_agg[side]
            if bucket["risk_amount"] > max_side_risk[side]:
                caps_hit.append({
                    "cap": "risk_or_leverage", "source": "existing",
                    "metric": f"{side}_risk",
                    "detail": f"既有{side}方向风险已超过上限，该方向新开仓额度为 0",
                    "current_pct": round(bucket["risk_amount"] / equity * 100.0, 3),
                    "limit_pct": round(
                        resolved_caps["max_direction_1n_risk_pct"] * 100.0, 3
                    ),
                })
            if bucket["notional"] > max_side_notional[side]:
                caps_hit.append({
                    "cap": "risk_or_leverage", "source": "existing",
                    "metric": f"{side}_leverage",
                    "detail": f"既有{side}方向杠杆已超过上限，该方向新开仓额度为 0",
                    "current_leverage": round(bucket["notional"] / equity, 3),
                    "limit_leverage": resolved_caps["max_direction_leverage"],
                })
        if cluster_active and max_cluster_risk is not None:
            for cluster, bucket in existing_agg["by_cluster_raw"].items():
                if bucket["risk_amount"] > max_cluster_risk:
                    caps_hit.append({
                        "cap": "cluster", "source": "existing",
                        "cluster": cluster,
                        "detail": f"既有持仓在簇「{cluster}」的风险已超过上限",
                        "current_risk_pct": round(
                            bucket["risk_amount"] / equity * 100.0, 3
                        ),
                        "limit_risk_pct": round(
                            resolved_caps["max_cluster_1n_risk_pct"] * 100.0, 3
                        ),
                    })
                if max_cluster_notional is not None and \
                        bucket["notional"] > max_cluster_notional:
                    caps_hit.append({
                        "cap": "cluster", "source": "existing",
                        "cluster": cluster,
                        "detail": f"既有持仓在簇「{cluster}」的名义杠杆已超过上限",
                        "current_leverage": round(bucket["notional"] / equity, 3),
                        "limit_leverage": resolved_caps["max_cluster_leverage"],
                    })

    ranked: list[tuple[tuple, Mapping[str, Any], str]] = []
    for row in rows:
        side = _direction(row)
        if side is None:
            summary["excluded"].append({"symbol": str(row.get("symbol") or ""), "reason": "无方向"})
            continue
        triggered, _ = _triggered_distance(row, side)
        if not triggered:
            summary["excluded"].append({"symbol": str(row.get("symbol") or ""), "reason": "未触发"})
            continue
        if not bool(row.get("warmup_ok", True)):
            summary["excluded"].append({"symbol": str(row.get("symbol") or ""), "reason": "预热不足"})
            continue
        ranked.append((_priority(row, side), row, side))
    ranked.sort(key=lambda item: item[0])

    # 回撤熔断：严格超过阈值时，本轮回调的新信号一律不开仓。既有持仓不强制平仓，
    # 其占用的预算仍计入 totals.existing_* 与方向/簇额度。
    if use_drawdown and dd_state is not None and dd_state["breached"]:
        cur = dd_state["current_pct"]
        limit = dd_state["limit_pct"]
        for _, row, side in ranked:
            summary["skipped"].append({
                "symbol": str(row.get("symbol") or ""),
                "side": side,
                "reason": f"回撤熔断：当前回撤 {cur:.2%} 已超过阈值 {limit:.2%}",
            })
        caps_hit.append({
            "cap": "drawdown",
            "current_pct": cur,
            "limit_pct": limit,
            "detail": f"回撤 {cur:.2%} 超过熔断阈值 {limit:.2%}，新开仓全部跳过",
        })
        for side in ("long", "short"):
            side_totals = totals[side]
            side_totals["risk_pct"] = round(
                side_totals["risk_amount"] / equity * 100.0, 3
            )
            side_totals["leverage"] = round(side_totals["notional"] / equity, 3)
        totals["risk_pct"] = round(totals["risk_amount"] / equity * 100.0, 3)
        totals["leverage"] = round(totals["notional"] / equity, 3)
        totals["notional"] = round(totals["notional"], 2)
        totals["risk_amount"] = round(totals["risk_amount"], 2)
        totals["long"]["notional"] = round(totals["long"]["notional"], 2)
        totals["short"]["notional"] = round(totals["short"]["notional"], 2)
        totals["long"]["risk_amount"] = round(totals["long"]["risk_amount"], 2)
        totals["short"]["risk_amount"] = round(totals["short"]["risk_amount"], 2)
        if use_existing and existing_agg is not None:
            _finalize_existing(totals, existing_agg, equity)
        _attach_drawdown(totals, dd_state)
        return summary

    for _, row, side in ranked:
        symbol = str(row.get("symbol") or "")
        decision = _mapping(row.get("decision"))
        # 止损由复权序列推导（price_basis=provider_adjusted_close），参考价必须取同一口径的
        # 复权收盘；混用原始收盘会让除权标的的每股风险被放大，单笔风险与名额随之失真。
        price = _number(row.get("adjusted_close"))
        if price is None:
            price = _number(row.get("close"))
        stop = _number(_mapping(decision.get("stops")).get(side))
        desired = _number(_mapping(decision.get("suggested_qty")).get(side))
        if price is None or price <= 0 or stop is None or desired is None:
            summary["skipped"].append({"symbol": symbol, "side": side, "reason": "缺少价格/止损/股数"})
            continue
        if desired <= 0:
            scale = _number(_mapping(decision.get("sizing")).get("state_scale"))
            reason = "市场状态不适用（系数 0）" if scale == 0.0 else "股数不足 1 股"
            summary["skipped"].append({"symbol": symbol, "side": side, "reason": reason})
            continue
        risk_per_share = abs(price - stop)
        if risk_per_share <= 0:
            summary["skipped"].append({"symbol": symbol, "side": side, "reason": "止损等于入场价"})
            continue

        # 簇归属：显式 clusters 映射优先；其次沿用同标的既有持仓的簇。
        cluster_key = _cluster_of(symbol, clusters)
        if cluster_key is None:
            cluster_key = existing_symbol_cluster.get(symbol)

        side_totals = totals[side]
        remaining_risk = min(
            max_total_risk - totals["risk_amount"],
            max_side_risk[side] - side_totals["risk_amount"],
        )
        remaining_notional = min(
            max_total_notional - totals["notional"],
            max_side_notional[side] - side_totals["notional"],
        )

        cluster_risk_remaining: float | None = None
        cluster_notional_remaining: float | None = None
        cluster_used_bucket: dict[str, float] | None = None
        if cluster_active and cluster_key is not None:
            cluster_used_bucket = cluster_used.setdefault(
                cluster_key, {"risk": 0.0, "notional": 0.0, "positions": 0.0}
            )
            cluster_risk_remaining = (
                max_cluster_risk - cluster_used_bucket["risk"]
            )
            cluster_notional_remaining = (
                max_cluster_notional - cluster_used_bucket["notional"]
            )
            remaining_risk = min(remaining_risk, cluster_risk_remaining)
            remaining_notional = min(
                remaining_notional, cluster_notional_remaining
            )

        if remaining_risk <= 0 or remaining_notional <= 0:
            cluster_blocks = (
                cluster_active
                and cluster_key is not None
                and cluster_used_bucket is not None
                and (
                    cluster_risk_remaining <= 0
                    or cluster_notional_remaining <= 0
                )
            )
            if cluster_blocks:
                summary["skipped"].append({
                    "symbol": symbol, "side": side,
                    "reason": f"簇「{cluster_key}」风险/杠杆额度已用尽",
                })
                caps_hit.append({
                    "cap": "cluster",
                    "cluster": cluster_key,
                    "detail": (
                        f"{symbol} {side} 所属簇「{cluster_key}」已达上限，"
                        "跳过新开仓"
                    ),
                    "current_risk_pct": round(
                        cluster_used_bucket["risk"] / equity * 100.0, 3
                    ),
                    "limit_risk_pct": round(
                        resolved_caps["max_cluster_1n_risk_pct"] * 100.0, 3
                    ),
                    "current_leverage": round(
                        cluster_used_bucket["notional"] / equity, 3
                    ),
                    "limit_leverage": resolved_caps["max_cluster_leverage"],
                })
            else:
                summary["skipped"].append({"symbol": symbol, "side": side, "reason": "风险预算已用尽"})
                caps_hit.append({"cap": "risk_or_leverage", "detail": f"{symbol} {side} 无剩余额度"})
            continue

        risk_cap_qty = int(remaining_risk // risk_per_share)
        notional_cap_qty = int(remaining_notional // price)
        cluster_risk_qty = (
            int(cluster_risk_remaining // risk_per_share)
            if cluster_risk_remaining is not None else None
        )
        cluster_notional_qty = (
            int(cluster_notional_remaining // price)
            if cluster_notional_remaining is not None else None
        )
        qty_caps = [risk_cap_qty, notional_cap_qty]
        if cluster_risk_qty is not None:
            qty_caps.append(cluster_risk_qty)
        if cluster_notional_qty is not None:
            qty_caps.append(cluster_notional_qty)
        allocated = int(min(desired, *qty_caps))
        capped = allocated < int(desired)
        if allocated <= 0:
            summary["skipped"].append({"symbol": symbol, "side": side, "reason": "额度不足 1 股"})
            continue

        risk_amount = allocated * risk_per_share
        notional = allocated * price
        totals["positions"] += 1
        totals["notional"] += notional
        totals["risk_amount"] += risk_amount
        side_totals["positions"] += 1
        side_totals["notional"] += notional
        side_totals["risk_amount"] += risk_amount
        if cluster_used_bucket is not None:
            cluster_used_bucket["risk"] += risk_amount
            cluster_used_bucket["notional"] += notional
            cluster_used_bucket["positions"] += 1.0

        if capped:
            caps_hit.append({
                "cap": "position",
                "detail": f"{symbol} {side} 建议 {int(desired)} 股，按上限裁剪为 {allocated} 股",
            })
            # 簇额度是裁剪约束之一时，额外留一条可机读的 cluster 证据。
            if (
                cluster_active
                and cluster_key is not None
                and cluster_risk_qty is not None
                and cluster_notional_qty is not None
                and allocated <= min(cluster_risk_qty, cluster_notional_qty)
            ):
                caps_hit.append({
                    "cap": "cluster",
                    "cluster": cluster_key,
                    "detail": (
                        f"{symbol} {side} 受簇「{cluster_key}」上限裁剪为 "
                        f"{allocated} 股"
                    ),
                    "current_risk_pct": round(
                        cluster_used_bucket["risk"] / equity * 100.0, 3
                    ),
                    "limit_risk_pct": round(
                        resolved_caps["max_cluster_1n_risk_pct"] * 100.0, 3
                    ),
                    "current_leverage": round(
                        cluster_used_bucket["notional"] / equity, 3
                    ),
                    "limit_leverage": resolved_caps["max_cluster_leverage"],
                })

        allocation: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "grade": _grade(row),
            "score": _number(_mapping(decision.get("rating")).get("score")),
            "price": round(price, 4),
            "stop": round(stop, 4),
            "risk_per_share": round(risk_per_share, 4),
            "qty": allocated,
            "suggested_qty": int(desired),
            "capped": capped,
            "risk_amount": round(risk_amount, 2),
            "notional": round(notional, 2),
            "funds": str(row.get("funds") or ""),
            "adx": _number(row.get("adx")),
            "relative_volume": _number(row.get("relative_volume")),
        }
        if cluster_active:
            allocation["cluster"] = cluster_key
        if use_existing and existing_agg is not None:
            baseline_cluster = (
                existing_agg["by_cluster_raw"].get(cluster_key or "未分类")
                if cluster_key is not None else None
            )
            allocation["existing_risk_amount"] = round(
                existing_agg["risk_amount"], 2
            )
            allocation["existing_notional"] = round(
                existing_agg["notional"], 2
            )
            allocation["existing_cluster"] = cluster_key
            allocation["existing_cluster_risk_amount"] = (
                round(baseline_cluster["risk_amount"], 2)
                if baseline_cluster is not None else 0.0
            )
            allocation["existing_cluster_notional"] = (
                round(baseline_cluster["notional"], 2)
                if baseline_cluster is not None else 0.0
            )
        summary["allocations"].append(allocation)

    for side in ("long", "short"):
        side_totals = totals[side]
        side_totals["risk_pct"] = round(side_totals["risk_amount"] / equity * 100.0, 3)
        side_totals["leverage"] = round(side_totals["notional"] / equity, 3)
    totals["risk_pct"] = round(totals["risk_amount"] / equity * 100.0, 3)
    totals["leverage"] = round(totals["notional"] / equity, 3)
    totals["notional"] = round(totals["notional"], 2)
    totals["risk_amount"] = round(totals["risk_amount"], 2)
    totals["long"]["notional"] = round(totals["long"]["notional"], 2)
    totals["short"]["notional"] = round(totals["short"]["notional"], 2)
    totals["long"]["risk_amount"] = round(totals["long"]["risk_amount"], 2)
    totals["short"]["risk_amount"] = round(totals["short"]["risk_amount"], 2)
    if use_existing and existing_agg is not None:
        _finalize_existing(totals, existing_agg, equity)
    if use_drawdown and dd_state is not None:
        _attach_drawdown(totals, dd_state)
    return summary


# Row status kinds.  The decision desk renders one empty state per kind, and the
# kind is decided here from data (never inferred in JavaScript).
STATUS_NO_DATA = "no_data"
STATUS_NOT_TRIGGERED = "not_triggered"
STATUS_NOT_APPLICABLE = "not_applicable"
STATUS_RISK_BLOCKED = "risk_blocked"
STATUS_EXECUTABLE = "executable"


def apply_market_cap(rows: Iterable[Mapping[str, Any]], gate: Any) -> list[dict]:
    """Return copies of the rows with the market gate applied to every side.

    The per-symbol quantity is recomputed from the base quantity and the capped
    side scale, so the allocator and the page keep reading one number.  The
    pre-gate scales are retained for audit.
    """

    cap = float(getattr(gate, "cap_scale", 1.0))
    capped_rows: list[dict] = []
    for row in rows:
        copied = dict(row)
        decision = copied.get("decision")
        if isinstance(decision, Mapping):
            decision = dict(decision)
            sizing = decision.get("sizing")
            if isinstance(sizing, Mapping):
                sizing = dict(sizing)
                scales = dict(sizing.get("side_scale") or {})
                capped_scales = {
                    side: min(float(value), cap) for side, value in scales.items()
                }
                base_qty = sizing.get("base_qty") or {}
                adjusted = {
                    side: int(float(base_qty.get(side) or 0) * capped_scales.get(side, 0.0))
                    for side in ("long", "short")
                }
                sizing["side_scale_before_market"] = scales
                sizing["side_scale"] = capped_scales
                sizing["market_cap"] = round(cap, 4)
                sizing["adjusted_qty"] = adjusted
                decision["sizing"] = sizing
                decision["suggested_qty"] = adjusted
            copied["decision"] = decision
        capped_rows.append(copied)
    return capped_rows



def _market_scaled_to_zero(sizing: Mapping[str, Any], regime: Mapping[str, Any]) -> bool:
    """True when the market gate (not the symbol state) zeroed an otherwise usable row."""

    if regime.get("applicable") is not True:
        return False
    scales = [float(value) for value in (sizing.get("side_scale") or {}).values()]
    return bool(scales) and max(scales) == 0.0 and _number(sizing.get("market_cap")) is not None

def classify_row_status(
    rows: Iterable[Mapping[str, Any]], portfolio: Mapping[str, Any] | None
) -> dict[str, str]:
    """Classify every row into one of the four empty-state kinds plus executable.

    The order matters: missing data outranks everything, a zero state scale is
    "not applicable" rather than "blocked", and only rows that the allocator
    trimmed or dropped count as risk-blocked.
    """

    plan = portfolio or {}
    funded = {
        str(item.get("symbol"))
        for item in plan.get("allocations") or []
        if isinstance(item, Mapping) and (_number(item.get("qty")) or 0) > 0
    }
    skipped = {
        str(item.get("symbol"))
        for item in plan.get("skipped") or []
        if isinstance(item, Mapping)
    }
    excluded: dict[str, str] = {}
    for item in plan.get("excluded") or []:
        if isinstance(item, Mapping):
            excluded[str(item.get("symbol"))] = str(item.get("reason") or "")

    status: dict[str, str] = {}
    for row in rows:
        symbol = str(row.get("symbol") or "")
        decision = _mapping(row.get("decision"))
        regime = _mapping(decision.get("regime"))
        sizing = _mapping(decision.get("sizing"))
        direction = _direction(row)
        triggered, _ = _triggered_distance(row, direction or "long")
        excluded_reason = excluded.get(symbol, "")
        if not decision or not regime or row.get("warmup_ok") is False or "预热不足" in excluded_reason:
            status[symbol] = STATUS_NO_DATA
        elif direction is None:
            status[symbol] = STATUS_NOT_APPLICABLE
        elif symbol in funded:
            status[symbol] = STATUS_EXECUTABLE
        elif _number(sizing.get("state_scale")) == 0.0 or regime.get("applicable") is False:
            status[symbol] = STATUS_NOT_APPLICABLE
        elif "无方向" in excluded_reason:
            status[symbol] = STATUS_NOT_APPLICABLE
        elif _market_scaled_to_zero(sizing, regime):
            status[symbol] = STATUS_RISK_BLOCKED
        elif symbol in skipped or (
            symbol in excluded and "未触发" not in excluded_reason
        ):
            status[symbol] = STATUS_RISK_BLOCKED
        elif not triggered:
            status[symbol] = STATUS_NOT_TRIGGERED
        else:
            status[symbol] = STATUS_EXECUTABLE
    return status
