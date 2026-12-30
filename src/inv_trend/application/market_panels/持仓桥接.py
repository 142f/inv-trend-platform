"""持仓台账 → 组合风控既有持仓字典的只读桥接。

台账（``application/positions``）是成交事件回放的事实源，而
``allocate_portfolio(existing=...)`` 只消费普通字典。本模块负责：

* 把 ``PositionLedger.replay()`` 的 ``Position`` 转成
  ``{symbol, side, qty, price, stop, cluster}``；
* 解析最新价 ``marks``（支持 ``(symbol, market)`` / 单 symbol 映射，或
  ``account_snapshot`` 返回的 ``{"positions": [...]}``）；
* 显式标注数据缺口：台账没有 stop 字段（stop 只存在于 intent 事件），
  缺失时 ``stop=None`` 并写 ``missing_stop`` gap，**不补任何默认止损**；
* 一次性把既有持仓与本轮新信号算完，返回带逐笔风险/名义的 bundle。

纯数据转换 + 可选的台账读取；不 import webapi，不写台账，不做成交回填。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping

from .组合风控 import allocate_portfolio

__all__ = [
    "existing_from_ledger",
    "existing_bundle",
    "plan_from_ledger",
]

_MISSING_STOP = "missing_stop"
_MISSING_MARK = "missing_mark"
_UNKNOWN_DIRECTION = "unknown_direction"
_INVALID_PRICE = "invalid_price"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def _resolve_ledger(ledger_or_path: Any) -> Any:
    """Accept a live ledger object or a path; lazy-import to avoid coupling."""

    if hasattr(ledger_or_path, "replay"):
        return ledger_or_path
    # 仅在真的传路径时导入，避免 market_panels 顶层强依赖 positions 包。
    from inv_trend.application.positions.ledger import PositionLedger

    return PositionLedger(Path(ledger_or_path))


def _normalize_key(symbol: Any, market: Any = None) -> tuple[str, str | None]:
    return str(symbol or "").upper(), (
        str(market).upper() if market not in (None, "") else None
    )


def _lookup_pair(
    mapping: Mapping[Any, Any],
    symbol: str,
    market: str | None,
) -> Any:
    """Look up by exact tuple / symbol, then case-insensitive normalized scan."""

    if not isinstance(mapping, Mapping):
        return None
    if market is not None:
        value = mapping.get((symbol, market))
        if value is not None:
            return value
        value = mapping.get((symbol.upper(), market.upper()))
        if value is not None:
            return value
    value = mapping.get(symbol)
    if value is not None:
        return value
    value = mapping.get(symbol.upper())
    if value is not None:
        return value

    upper_symbol = symbol.upper()
    upper_market = market.upper() if market else None
    for key, raw in mapping.items():
        if isinstance(key, tuple) and len(key) >= 2:
            key_sym = str(key[0]).upper()
            key_mkt = str(key[1]).upper()
            if key_sym == upper_symbol and (
                upper_market is None or key_mkt == upper_market
            ):
                return raw
        elif isinstance(key, str) and key.upper() == upper_symbol:
            return raw
    return None


def _extract_mark_map(marks: Any) -> dict[Any, float]:
    """Normalize marks into a symbol/key -> price map.

    Accepts:

    * ``{(symbol, market): price}`` or ``{symbol: price}``;
    * ``account_snapshot`` 的返回（含 ``positions`` 行，取 ``mark_price``，
      回退 ``price``/``avg_price``）;
    * 快照行列表（``[{symbol, market, mark_price}, ...]``）。
    """

    if marks is None:
        return {}

    rows: Iterable[Any] | None = None
    if isinstance(marks, Mapping):
        if isinstance(marks.get("positions"), (list, tuple)):
            rows = marks["positions"]
        else:
            return {k: v for k, v in marks.items()}
    elif isinstance(marks, (list, tuple)):
        rows = marks

    result: dict[Any, float] = {}
    if rows is not None:
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            symbol = row.get("symbol")
            if not symbol:
                continue
            price = _number(row.get("mark_price"))
            if price is None:
                price = _number(row.get("price"))
            if price is None:
                price = _number(row.get("avg_price"))
            if price is None or price <= 0:
                continue
            market = row.get("market")
            if market:
                result[(str(symbol).upper(), str(market).upper())] = price
            result[str(symbol).upper()] = price
    return result


def _resolve_stop(
    stops: Any,
    symbol: str,
    market: str | None,
    side: str,
) -> tuple[float | None, bool]:
    """Return (stop, found).  Missing/unknown stop is never defaulted."""

    if not isinstance(stops, Mapping):
        return None, False
    raw = _lookup_pair(stops, symbol, market)
    if raw is None:
        return None, False
    if isinstance(raw, Mapping):
        # 支持 {symbol: {"long": 120.0, "short": 130.0}} 或 {"stop": x}
        candidate = raw.get(side)
        if candidate is None:
            candidate = raw.get("stop")
        if candidate is None:
            candidate = raw.get("price")
        raw = candidate
    value = _number(raw)
    if value is None or value <= 0:
        return None, False
    return value, True


def _resolve_cluster(clusters: Any, symbol: str, market: str | None) -> str | None:
    if not isinstance(clusters, Mapping):
        return None
    value = _lookup_pair(clusters, symbol, market)
    if value is None or value == "":
        return None
    return str(value)


def _side_of(position: Any, qty: float) -> tuple[str | None, bool]:
    """Map ledger integer direction (+1 long / -1 short) or string side."""

    direction = getattr(position, "direction", None)
    if isinstance(direction, bool):
        direction = None
    if isinstance(direction, (int, float)):
        if direction > 0:
            return "long", True
        if direction < 0:
            return "short", True
        return None, False
    if isinstance(direction, str) and direction.lower() in ("long", "short"):
        return direction.lower(), True
    # 最后兜底：qty 带符号时按符号推断（台账正常 qty 为正，direction 非 0）。
    if qty < 0:
        return "short", True
    return None, False


def existing_from_ledger(
    ledger_or_path: Any,
    *,
    marks: Any = None,
    clusters: Mapping[str, str] | None = None,
    stops: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Convert ledger positions into ``allocate_portfolio(existing=...)`` items.

    Returns
    -------
    (existing, gaps)
        ``existing`` 每项为
        ``{symbol, side, qty, price, stop, cluster, market, price_basis}``；
        ``price`` 优先取 marks 最新价，缺失时回退 ``avg_price`` 并产生
        ``missing_mark`` gap。``stop`` 缺失时为 ``None`` 并产生
        ``missing_stop`` gap——**不补默认止损**；分配器对无止损持仓按 0 风险
        计入预算，调用方需通过 ``stops`` 或 intent 事件补齐。
        ``gaps`` 为 ``{code, symbol, market, message}`` 列表。
    """

    ledger = _resolve_ledger(ledger_or_path)
    positions = ledger.replay()
    mark_map = _extract_mark_map(marks)

    existing: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []

    for composite_key, position in positions.items():
        symbol = str(getattr(position, "symbol", None) or composite_key[0])
        market = getattr(position, "market", None)
        market = str(market) if market else (
            str(composite_key[1]) if isinstance(composite_key, tuple) and len(composite_key) > 1 else None
        )
        qty = abs(_number(getattr(position, "qty", None)) or 0.0)
        avg_price = _number(getattr(position, "avg_price", None))

        mark = _lookup_pair(mark_map, symbol, market)
        price_basis = "mark"
        price = mark
        if price is None:
            price = avg_price
            price_basis = "avg_price"
            gaps.append({
                "code": _MISSING_MARK,
                "symbol": symbol,
                "market": market,
                "message": (
                    f"「{symbol}」无最新价，价格与名义按成本价 {avg_price} 估值"
                ),
            })

        if qty <= 0 or price is None or price <= 0:
            gaps.append({
                "code": _INVALID_PRICE,
                "symbol": symbol,
                "market": market,
                "message": f"「{symbol}」qty/price 无效，已跳过该持仓",
            })
            continue

        side, direction_known = _side_of(position, qty)
        if side is None:
            gaps.append({
                "code": _UNKNOWN_DIRECTION,
                "symbol": symbol,
                "market": market,
                "message": (
                    f"「{symbol}」direction 无法识别且 qty 无符号，"
                    "方向风险未计入，需人工确认多空"
                ),
            })

        stop, stop_found = _resolve_stop(stops, symbol, market, side or "long")
        if not stop_found:
            gaps.append({
                "code": _MISSING_STOP,
                "symbol": symbol,
                "market": market,
                "message": (
                    f"「{symbol}」台账无 stop（止损仅存于 intent 事件），"
                    "stop=None 且未补默认值；分配器按 0 单笔风险占用，"
                    "请通过 stops 映射或 intent 回放补齐"
                ),
            })

        cluster = _resolve_cluster(clusters, symbol, market)
        if cluster is None:
            cluster = getattr(position, "cluster", None)

        existing.append({
            "symbol": symbol,
            "side": side,
            "qty": qty,
            "price": price,
            "stop": stop,
            "cluster": cluster,
            "market": market,
            "price_basis": price_basis,
            "direction_known": direction_known,
        })

    return existing, gaps


def existing_bundle(
    ledger_or_path: Any,
    *,
    marks: Any = None,
    clusters: Mapping[str, str] | None = None,
    stops: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Dict form of :func:`existing_from_ledger` for JSON-friendly callers."""

    existing, gaps = existing_from_ledger(
        ledger_or_path, marks=marks, clusters=clusters, stops=stops
    )
    return {"existing": existing, "gaps": gaps}


def plan_from_ledger(
    rows: Iterable[Mapping[str, Any]],
    ledger_or_path: Any,
    *,
    equity: float,
    risk_pct: float,
    stop_n: float,
    caps: Mapping[str, float] | None = None,
    marks: Any = None,
    clusters: Mapping[str, str] | None = None,
    stops: Mapping[str, Any] | None = None,
    drawdown: Any = None,
) -> dict[str, Any]:
    """Build existing positions from the ledger and allocate new signals.

    Returns
    -------
    dict
        ``{"plan": allocate_portfolio(...), "existing": [...], "gaps": [...]}``.

    ``existing`` 中每笔都会附加：

    * ``notional`` = ``qty × price``；
    * ``risk_amount`` = ``qty × |price − stop|``，stop 缺失时为 ``None``
      （区别于“风险为 0”的真实止损）。

    注意：分配器对缺失 stop 的既有持仓按 0 风险计入预算，因此
    ``plan.totals.existing_risk_amount`` 可能低于真实风险；缺口见 ``gaps``
    的 ``missing_stop``，调用方应先补齐 stops 再用于实盘预算。
    """

    existing, gaps = existing_from_ledger(
        ledger_or_path, marks=marks, clusters=clusters, stops=stops
    )

    plan = allocate_portfolio(
        rows,
        equity=equity,
        risk_pct=risk_pct,
        stop_n=stop_n,
        caps=caps,
        existing=existing,
        clusters=clusters,
        drawdown=drawdown,
    )

    for item in existing:
        item["notional"] = round(item["qty"] * item["price"], 2)
        if item["stop"] is not None:
            item["risk_amount"] = round(
                item["qty"] * abs(item["price"] - item["stop"]), 2
            )
        else:
            item["risk_amount"] = None

    return {"plan": plan, "existing": existing, "gaps": gaps}
