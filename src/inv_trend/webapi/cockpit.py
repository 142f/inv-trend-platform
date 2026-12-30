"""单页工作台首屏聚合：一次请求取齐各子块，任一块缺失都不拖垮整体。

每个子块（meta/行情/决策摘要/组合/运维/注册表）独立 try/except 与三态降级，
顶层 ``gaps`` 汇总人话原因。聚合只复用 ``quote_helpers`` / 各视图模块，
不复制决策卡或 K 线装配逻辑。
"""

from __future__ import annotations

from typing import Any

from inv_trend.webapi import service
from inv_trend.webapi.ops_view import events_view, health_view
from inv_trend.webapi.portfolio import portfolio_view
from inv_trend.webapi.positions_view import positions_snapshot
from inv_trend.webapi.quote_helpers import build_decision_summary
from inv_trend.webapi.settings import WebApiSettings
from inv_trend.webapi.snapshot import SnapshotMissing, SnapshotStore
from inv_trend.webapi.strategies import RegistryMissing, load_registry

__all__ = ["bootstrap"]


def _safe(fn, fallback, gaps: list[str], label: str) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - 聚合端点必须吞掉单块异常并降级
        message = f"{label}不可用：{exc.__class__.__name__}: {exc}"
        gaps.append(message)
        return fallback


def _add_gap(gaps: list[str], message: str | None) -> None:
    """汇总子块的人话原因，去重；empty 属于正常状态，不进 gaps。"""

    if message and message not in gaps:
        gaps.append(str(message))


def bootstrap(
    snapshot: SnapshotStore,
    cfg: WebApiSettings,
    *,
    market: str | None = None,
    symbol: str | None = None,
    symbols: str | None = None,
    quote_limit: int = 60,
) -> dict:
    """首屏聚合。返回字段与前端 cockpit 契约对齐；缺失块给空集合 + gaps。"""

    gaps: list[str] = []

    # ---- as_of / meta -----------------------------------------------------
    as_of = _safe(
        lambda: snapshot.quotes().get("as_of"),
        None,
        gaps,
        "快照行情",
    )
    meta = _safe(
        lambda: service.build_fresh_meta(snapshot.meta()),
        None,
        gaps,
        "市场元信息",
    )

    # ---- 指数与行情表 -----------------------------------------------------
    indices = _safe(lambda: snapshot.indices(), [], gaps, "指数行情")
    quote_rows: list[dict] = []
    try:
        quote_rows = snapshot.quote_rows()
    except SnapshotMissing as exc:
        gaps.append(f"成分股行情不可用：{exc}")
        quote_rows = []

    effective_limit = min(max(1, int(quote_limit or 60)), cfg.max_quote_rows)
    filtered, matched_total = service.filter_quotes(
        quote_rows,
        market=market,
        symbols=symbols,
        limit=effective_limit,
        return_total=True,
    )
    quotes = {
        "rows": filtered,
        "total": matched_total,
        "returned": len(filtered),
        "limit": effective_limit,
        "truncated": matched_total > len(filtered),
    }

    # ---- 决策摘要（市场状态 + 自选 + 持仓三态） ---------------------------
    def _summary() -> dict:
        return build_decision_summary(snapshot, cfg, symbols)

    summary_payload = _safe(_summary, None, gaps, "决策摘要")
    if summary_payload is None:
        positions = positions_snapshot(cfg.positions_snapshot_path)
        summary = {
            "market_state": None,
            "positions": positions,
        }
    else:
        summary = {
            "market_state": summary_payload.get("market_state"),
            "positions": summary_payload.get("positions"),
        }
    summary_positions = summary.get("positions") or {}
    if summary_positions.get("status") == "unavailable":
        _add_gap(gaps, summary_positions.get("reason"))

    # ---- 组合风险 ---------------------------------------------------------
    def _portfolio() -> dict:
        positions = positions_snapshot(cfg.positions_snapshot_path)
        return portfolio_view(positions, quote_rows)

    portfolio = _safe(
        _portfolio,
        {
            "status": "unavailable",
            "reason": "组合视图计算异常",
            "as_of": None,
            "totals": {
                "count": 0, "notional": 0.0, "market_value": 0.0,
                "unrealized_pnl": 0.0, "pnl_pct": None,
                "largest_weight": None, "hhi": None,
            },
            "rows": [],
            "clusters": [],
            "drawdown": {"status": "unavailable", "current_pct": None, "peak": None,
                         "reason": "组合视图计算异常，回撤不可用"},
            "gaps": ["组合视图计算异常"],
        },
        gaps,
        "组合视图",
    )
    if portfolio.get("status") == "unavailable":
        _add_gap(gaps, portfolio.get("reason"))

    # ---- 运维（心跳 + 事件），各自独立降级 --------------------------------
    health = health_view(cfg.ops_state_path)
    events = events_view(cfg.ops_events_path, limit=50)
    if health.get("status") == "unavailable":
        _add_gap(gaps, health.get("reason") or "运维心跳不可用")
    if events.get("status") == "unavailable":
        _add_gap(gaps, events.get("reason") or "运维事件不可用")

    ops = {"health": health, "events": events}

    # ---- 策略注册表 -------------------------------------------------------
    strategies: list[dict] = []
    try:
        strategies = load_registry(cfg.strategy_registry_path)
    except RegistryMissing as exc:
        gaps.append(str(exc))

    return {
        "as_of": as_of,
        "meta": meta,
        "summary": summary,
        "indices": indices,
        "quotes": quotes,
        "portfolio": portfolio,
        "ops": ops,
        "strategies": strategies,
        "gaps": gaps,
    }
