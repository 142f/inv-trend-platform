"""行情/K 线/决策卡的共享装配（app 端点与 cockpit 聚合共用，禁止复制两份）。

只做只读快照读取与既有纯函数编排：不 import application/adapters/monitoring，
不写任何文件。标的解析、K 线候选键、切片口径与原 ``app.py`` 内联实现逐行一致。
"""

from __future__ import annotations

from fastapi import HTTPException

from inv_trend.data.indicators import trend_metrics

from inv_trend.webapi import service
from inv_trend.webapi.decision import decision_card, market_state
from inv_trend.webapi.fundamentals import FundamentalsMissing, fundamentals_panel, load_fundamentals
from inv_trend.webapi.positions_view import positions_snapshot
from inv_trend.webapi.settings import WebApiSettings
from inv_trend.webapi.snapshot import SnapshotMissing, SnapshotStore


def kline_payload(snapshot: SnapshotStore, market: str, symbol: str) -> dict:
    """按候选键依次尝试：原样代码优先，归一化代码兜底（兼容带前缀/后缀的写法）。"""
    last_error: SnapshotMissing | None = None
    for candidate_market, candidate_symbol in service.symbol_candidates(market, symbol):
        try:
            return snapshot.kline(candidate_market, candidate_symbol)
        except SnapshotMissing as exc:
            last_error = exc
    assert last_error is not None
    raise last_error


def resolve_quote(snapshot: SnapshotStore, market: str, symbol: str) -> dict | None:
    """在成分股与指数中按候选键找行情行；找不到返回 None（由调用方决定 404/降级）。"""

    key_market, key_symbol = service.canonical_symbol(market, symbol)

    def row_key(row: dict) -> tuple[str, str]:
        return service.canonical_symbol(str(row.get("market", "")), str(row.get("symbol", "")))

    def exact(row: dict, candidate: tuple[str, str]) -> bool:
        return (
            str(row.get("market", "")).upper(),
            str(row.get("symbol", "")).upper(),
        ) == candidate

    candidates = service.symbol_candidates(market, symbol)
    for candidate in candidates:
        row = next(
            (r for r in (*snapshot.quote_rows(), *snapshot.indices()) if exact(r, candidate)),
            None,
        )
        if row is not None:
            return row

    wanted = {row_key({"market": m, "symbol": s}) for m, s in candidates}
    for pool in (snapshot.quote_rows(), snapshot.indices()):
        row = next((r for r in pool if row_key(r) in wanted), None)
        if row is not None:
            return row
    return None


def load_bars(
    snapshot: SnapshotStore,
    cfg: WebApiSettings,
    market: str,
    symbol: str,
    quote: dict | None = None,
) -> list[dict]:
    """取已切片的 K 线；K 线文件缺失时返回空列表（调用方按样本不足处理，不伪造）。"""

    target_market = str((quote or {}).get("market") or market)
    target_symbol = str((quote or {}).get("symbol") or symbol)
    try:
        payload = kline_payload(snapshot, target_market, target_symbol)
    except SnapshotMissing:
        return []
    return service.slice_bars(payload.get("bars") or [], cfg.max_kline_bars)


def decision_card_for(
    snapshot: SnapshotStore,
    cfg: WebApiSettings,
    market: str,
    symbol: str,
) -> dict:
    """原 ``app.py::_card``：解析行情 → K 线 → 基本面（缺失可降级）→ 决策卡。"""

    key_market, key_symbol = service.canonical_symbol(market, symbol)
    quote = resolve_quote(snapshot, market, symbol)
    if quote is None:
        raise HTTPException(status_code=404, detail=f"标的不在快照中: {key_market}:{key_symbol}")
    bars = load_bars(snapshot, cfg, market, symbol, quote)
    try:
        fundamentals_doc = fundamentals_panel(
            key_market,
            key_symbol,
            load_fundamentals(cfg.fundamentals_path),
            snapshot.quote_rows(),
        )
    except FundamentalsMissing:
        fundamentals_doc = None
    return decision_card(market, symbol, quote, bars, fundamentals=fundamentals_doc)


def build_decision_summary(
    snapshot: SnapshotStore,
    cfg: WebApiSettings,
    symbols: str | None = None,
) -> dict:
    """原 ``/api/decision/summary`` 的装配体：市场状态 + 自选卡 + 持仓三态。

    自选列表中单个标的 404 不影响整体（保持既有行为：该标的给 insufficient_data 占位）。
    """

    index_metrics: dict[str, dict] = {}
    for index in snapshot.indices():
        try:
            payload = kline_payload(snapshot, str(index.get("market", "")), str(index.get("symbol", "")))
            index_metrics[str(index.get("symbol") or "")] = trend_metrics(
                service.slice_bars(payload.get("bars") or [], cfg.max_kline_bars),
                as_of=payload.get("as_of"),
            )
        except SnapshotMissing:
            continue
    state = market_state(snapshot.indices(), index_metrics, snapshot.quote_rows())

    wanted = service.parse_symbol_filter(symbols) or set()
    watchlist: list[dict] = []
    for market, symbol in list(wanted)[:8]:
        try:
            card = decision_card_for(snapshot, cfg, market, symbol)
        except HTTPException as exc:
            watchlist.append({
                "market": market, "symbol": symbol, "name": None,
                "status": "insufficient_data", "stance": "unknown",
                "headline": str(exc.detail), "action": "无结论",
            })
            continue
        watchlist.append({
            "market": card.get("market"), "symbol": card.get("symbol"), "name": card.get("name"),
            "status": card.get("status"), "stance": card.get("stance"),
            "stance_label": card.get("stance_label"), "headline": card.get("headline"),
            "action": card.get("action"), "confidence": card.get("confidence"),
            "data_time": card.get("data_time"), "gaps": card.get("gaps") or [],
        })

    positions = positions_snapshot(cfg.positions_snapshot_path)
    return {
        "as_of": snapshot.quotes().get("as_of"),
        "market_state": state,
        "watchlist": watchlist,
        "positions": positions,
        "disclaimer": "规则化结论 + 快照数据，仅研究用途，不构成投资建议",
    }
