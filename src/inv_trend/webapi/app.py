"""FastAPI 应用装配：只读 API + 静态前端，统一 CSP 与错误契约。"""

from __future__ import annotations

from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from inv_trend.core.成本口径_v1 import load_cost_model
from inv_trend.data.chinext_dividend_reference import DIVIDEND_KEY, GROWTH_KEY, reading_from_bars
from inv_trend.data.indicators import trend_metrics

from inv_trend.webapi import service
from inv_trend.webapi.cockpit import bootstrap as cockpit_bootstrap
from inv_trend.webapi.fundamentals import (
    FundamentalsMissing,
    fundamentals_panel,
    load_fundamentals,
)
from inv_trend.webapi.ops_view import events_view, health_view
from inv_trend.webapi.portfolio import portfolio_view
from inv_trend.webapi.positions_view import positions_snapshot
from inv_trend.webapi.quote_helpers import (
    build_decision_summary,
    decision_card_for,
    kline_payload as _kline_payload,
    load_bars,
    resolve_quote,
)
from inv_trend.webapi.strategies import (
    DEFAULT_PORTFOLIO_SYMBOLS,
    RegistryMissing,
    build_result,
    evaluate_client_example,
    evaluate_ema,
    evaluate_portfolio,
    evaluate_trend,
    evaluate_turtle,
    find_strategy,
    load_registry,
    timed_evaluate,
    target_dict,
    unavailable_result,
)
from inv_trend.webapi.schemas import (
    IndicatorsResponse,
    KlineResponse,
    MetaResponse,
    QuoteDetailResponse,
    QuoteListResponse,
    ReferenceReading,
    SearchResponse,
)
from inv_trend.webapi.settings import WebApiSettings
from inv_trend.webapi.snapshot import SnapshotMissing, SnapshotStore

CSP = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def create_app(settings: WebApiSettings | None = None) -> FastAPI:
    resolved = settings or WebApiSettings.from_env()
    store = SnapshotStore(resolved.snapshot_dir())
    app = FastAPI(title="行情终端只读 API", version="1.0.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.state.settings = resolved
    app.state.store = store

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.exception_handler(SnapshotMissing)
    async def snapshot_missing_handler(_: Request, exc: SnapshotMissing):
        return JSONResponse(status_code=503, content={"detail": str(exc), "kind": "snapshot_missing"})

    def get_store() -> SnapshotStore:
        return app.state.store

    def get_settings() -> WebApiSettings:
        return app.state.settings

    @app.get("/healthz")
    def healthz(snapshot: SnapshotStore = Depends(get_store)) -> dict:
        ready = snapshot.exists()
        return {"status": "ok" if ready else "degraded", "snapshot_ready": ready}

    @app.get("/api/meta", response_model=MetaResponse)
    def meta(snapshot: SnapshotStore = Depends(get_store)) -> dict:
        return service.build_fresh_meta(snapshot.meta())

    @app.get("/api/quotes", response_model=QuoteListResponse)
    def quotes(
        market: str | None = Query(None, description="A / HK / US"),
        q: str | None = Query(None, description="代码或名称关键字"),
        symbols: str | None = Query(None, description="US:AAPL,A:600519"),
        limit: int = Query(200, ge=1, le=1000),
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        effective_limit = min(limit, cfg.max_quote_rows)
        rows, matched_total = service.filter_quotes(
            snapshot.quote_rows(),
            market=market,
            query=q,
            symbols=symbols,
            limit=effective_limit,
            return_total=True,
        )
        return {
            "as_of": snapshot.quotes().get("as_of"),
            "total": len(rows),
            "rows": rows,
            "indices": snapshot.indices(),
            "matched_total": matched_total,
            "returned": len(rows),
            "limit": effective_limit,
            "truncated": matched_total > len(rows),
        }

    @app.get("/api/quotes/{market}/{symbol}", response_model=QuoteDetailResponse)
    def quote_detail(
        market: str,
        symbol: str,
        snapshot: SnapshotStore = Depends(get_store),
    ) -> dict:
        key_market, key_symbol = service.canonical_symbol(market, symbol)
        candidates = service.symbol_candidates(market, symbol)

        def row_key(row: dict) -> tuple[str, str]:
            return service.canonical_symbol(str(row.get("market", "")), str(row.get("symbol", "")))

        def exact(row: dict, candidate: tuple[str, str]) -> bool:
            return (str(row.get("market", "")).upper(), str(row.get("symbol", "")).upper()) == candidate

        # 候选键逐个精确比对：原样优先（SH000001 走指数），再做归一化匹配（600519.SH → 600519）
        row = None
        kind = "constituent"
        for candidate in candidates:
            row = next((r for r in snapshot.quote_rows() if exact(r, candidate)), None)
            if row is not None:
                kind = "constituent"
                break
            row = next((r for r in snapshot.indices() if exact(r, candidate)), None)
            if row is not None:
                kind = "index"
                break
        if row is None:
            wanted = {row_key({"market": m, "symbol": s}) for m, s in candidates}
            for pool, pool_kind in ((snapshot.quote_rows(), "constituent"), (snapshot.indices(), "index")):
                row = next((r for r in pool if row_key(r) in wanted), None)
                if row is not None:
                    kind = pool_kind
                    break
        if row is None:
            raise HTTPException(status_code=404, detail=f"标的不在快照中: {key_market}:{key_symbol}")

        closes: list[float] = []
        try:
            # 用命中行自身的 market/symbol 取 K 线，避免指数被再次归一化成同名个股
            bars = _kline_payload(snapshot, str(row.get("market", "")), str(row.get("symbol", ""))).get("bars") or []
            closes = [b.get("close") for b in service.slice_bars(bars, 60) if not service.is_null(b.get("close"))]
        except SnapshotMissing:
            bars = []
        meta_markets = snapshot.meta().get("markets") or {}
        meta_market = {
            service.canonical_symbol(str(k), "")[0]: v for k, v in meta_markets.items()
        }.get(key_market) or {}
        return {
            "quote": row,
            "kind": kind,
            "stats": service.derive_stats(row),
            "recent_closes": closes,
            "source": row.get("source") or meta_market.get("source"),
            "data_gaps": service.describe_gaps(row, meta_market),
        }

    @app.get("/api/kline/{market}/{symbol}", response_model=KlineResponse)
    def kline(
        market: str,
        symbol: str,
        limit: int = Query(250, ge=1, le=2000),
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        payload = _kline_payload(snapshot, market, symbol)
        bars = service.slice_bars(payload.get("bars") or [], min(limit, cfg.max_kline_bars))
        return {
            "market": payload.get("market", market.upper()),
            "symbol": payload.get("symbol", symbol.upper()),
            "adjust": payload.get("adjust"),
            "source": payload.get("source"),
            "as_of": payload.get("as_of"),
            "bars": bars,
        }

    @app.get("/api/indicators/{market}/{symbol}", response_model=IndicatorsResponse)
    def indicators(
        market: str,
        symbol: str,
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """派生指标：直接复用 data.indicators.trend_metrics()，不另起一套口径。"""

        key_market, key_symbol = service.canonical_symbol(market, symbol)
        payload = _kline_payload(snapshot, market, symbol)
        bars = service.slice_bars(payload.get("bars") or [], cfg.max_kline_bars)
        metrics = trend_metrics(bars, as_of=payload.get("as_of"))
        return {
            "market": payload.get("market", key_market),
            "symbol": payload.get("symbol", key_symbol),
            "as_of": metrics.get("as_of"),
            "last_bar": metrics.get("last_bar"),
            "bar_count": metrics.get("bar_count") or 0,
            "source": payload.get("source"),
            "trend_score": metrics.get("trend_score"),
            "warmup_ok": bool(metrics.get("warmup_ok")),
            "missing": metrics.get("missing") or [],
            "groups": service.indicator_groups(metrics),
        }

    @app.get("/api/references/chinext-dividend-ratio", response_model=ReferenceReading)
    def chinext_dividend_ratio(snapshot: SnapshotStore = Depends(get_store)) -> dict:
        """创业板指 / 中证红利。只读参考，不参与其他标的的指标或信号。"""

        bars: dict[tuple[str, str], list] = {}
        for key in (GROWTH_KEY, DIVIDEND_KEY):
            try:
                bars[key] = snapshot.kline(*key).get("bars") or []
            except SnapshotMissing:
                bars[key] = []
        return reading_from_bars(bars)

    @app.get("/api/search", response_model=SearchResponse)
    def search(
        q: str = Query("", description="关键字"),
        limit: int = Query(20, ge=1, le=100),
        snapshot: SnapshotStore = Depends(get_store),
    ) -> dict:
        return {"query": q, "rows": service.search_rows(snapshot.quote_rows(), q, limit)}

    @app.get("/api/fundamentals/{market}/{symbol}")
    def fundamentals(
        market: str,
        symbol: str,
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """基本面 + 估值分位 + 同侪对比。缺失一律显式 unavailable，不补零。"""

        try:
            document = load_fundamentals(cfg.fundamentals_path)
        except FundamentalsMissing as exc:
            key_market, key_symbol = service.canonical_symbol(market, symbol)
            return fundamentals_panel(key_market, key_symbol, None, snapshot.quote_rows()) | {"reason": str(exc)}
        return fundamentals_panel(market, symbol, document, snapshot.quote_rows())

    def _card(market: str, symbol: str, snapshot: SnapshotStore, cfg: WebApiSettings) -> dict:
        # 共享装配抽到 quote_helpers，cockpit 聚合复用同一份实现。
        return decision_card_for(snapshot, cfg, market, symbol)

    @app.get("/api/decision/{market}/{symbol}")
    def decision(
        market: str,
        symbol: str,
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """一句话结论 + 依据 + 触发/失效条件。数据不足时 status=insufficient_data。"""

        return _card(market, symbol, snapshot, cfg) | {
            "disclaimer": "规则化结论，仅研究用途，不构成投资建议"
        }

    @app.get("/api/decision/summary")
    def decision_summary(
        symbols: str | None = Query(None, description="US:AAPL,A:600519，最多 8 个"),
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """首页决策卡：市场状态 + 自选/指定标的结论 + 持仓台账状态。"""

        return build_decision_summary(snapshot, cfg, symbols)

    # ------------------------------------------------------------------
    # 单页工作台（cockpit）后端聚合与策略注册表
    # ------------------------------------------------------------------

    @app.get("/api/cockpit/bootstrap")
    def cockpit_bootstrap_endpoint(
        market: str | None = Query(None),
        symbol: str | None = Query(None),
        symbols: str | None = Query(None, description="US:AAPL,A:600519，可选"),
        quote_limit: int = Query(60, ge=1, le=200),
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """首屏一次取齐：meta/行情/决策摘要/组合/运维/策略注册表。各块独立降级。"""

        return cockpit_bootstrap(
            snapshot, cfg,
            market=market, symbol=symbol, symbols=symbols, quote_limit=quote_limit,
        )

    @app.get("/api/positions")
    def positions_endpoint(cfg: WebApiSettings = Depends(get_settings)) -> dict:
        """持仓三态快照（ok/empty/unavailable），只读文件。"""

        return positions_snapshot(cfg.positions_snapshot_path)

    @app.get("/api/portfolio")
    def portfolio_endpoint(
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """组合风险视图：权重/行业聚类/回撤；持仓或行情缺失均显式降级。"""

        positions = positions_snapshot(cfg.positions_snapshot_path)
        try:
            quote_rows = snapshot.quote_rows()
        except SnapshotMissing:
            quote_rows = []
        return portfolio_view(positions, quote_rows)

    @app.get("/api/ops/health")
    def ops_health_endpoint(cfg: WebApiSettings = Depends(get_settings)) -> dict:
        """运维心跳；文件缺失返回 unavailable 与生成命令提示。"""

        return health_view(cfg.ops_state_path)

    @app.get("/api/ops/events")
    def ops_events_endpoint(
        limit: int = Query(50, ge=1, le=1000),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """CLI 导出的事件快照；文件缺失返回 unavailable。"""

        return events_view(cfg.ops_events_path, limit=limit)

    @app.get("/api/strategies")
    def strategies_endpoint(cfg: WebApiSettings = Depends(get_settings)) -> dict:
        """策略注册表（数据文件）；注册表缺失时 200 + unavailable，不抛 500。"""

        try:
            items = load_registry(cfg.strategy_registry_path)
        except RegistryMissing as exc:
            return {"status": "unavailable", "reason": str(exc), "strategies": []}
        return {"status": "ok", "strategies": items}

    @app.get("/api/strategies/{strategy_id}")
    def strategy_detail_endpoint(
        strategy_id: str,
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        try:
            items = load_registry(cfg.strategy_registry_path)
        except RegistryMissing as exc:
            return {"status": "unavailable", "reason": str(exc), "strategy": None}
        meta = find_strategy(items, strategy_id)
        if meta is None:
            raise HTTPException(status_code=404, detail=f"未知策略：{strategy_id}")
        return {"status": "ok", "strategy": meta}

    def _error_strategy(meta, exc: Exception, *, target, as_of, engine: str) -> dict:
        return build_result(
            meta,
            status="error",
            reason=f"{exc.__class__.__name__}: {exc}",
            target=target,
            as_of=as_of,
            gaps=[f"求值内部异常：{exc.__class__.__name__}"],
            compute={"engine": engine},
        )

    @app.get("/api/strategies/{strategy_id}/evaluate")
    def strategy_evaluate_endpoint(
        strategy_id: str,
        market: str | None = Query(None),
        symbol: str | None = Query(None),
        symbols: str | None = Query(None, description="组合回放：US:AAPL,A:600519"),
        snapshot: SnapshotStore = Depends(get_store),
        cfg: WebApiSettings = Depends(get_settings),
    ) -> dict:
        """服务端策略求值。资产缺失→unavailable，样本不足→insufficient_data，异常→error。"""

        try:
            registry = load_registry(cfg.strategy_registry_path)
        except RegistryMissing as exc:
            return unavailable_result(None, str(exc))

        meta = find_strategy(registry, strategy_id)
        if meta is None:
            raise HTTPException(status_code=404, detail=f"未知策略：{strategy_id}")

        # client 模式：后端只登记元数据，求值明确不可用（前端适配器负责计算）。
        if meta.get("mode") == "client":
            return evaluate_client_example(meta)

        # ---- 组合回放：多标的 + 成本配置 ----------------------------------
        if strategy_id == "portfolio_backtest":
            try:
                cost_model = load_cost_model(path=cfg.cost_model_path)
            except (FileNotFoundError, ValueError, KeyError) as exc:
                return unavailable_result(
                    meta,
                    f"成本口径配置不可用：{exc}",
                    engine="core.成本口径_v1",
                )

            try:
                all_rows = snapshot.quote_rows()
            except SnapshotMissing:
                all_rows = []
            wanted = service.parse_symbol_filter(symbols)
            if not wanted:
                wanted = {
                    service.canonical_symbol(r.get("market"), r.get("symbol"))
                    for r in all_rows[:DEFAULT_PORTFOLIO_SYMBOLS]
                }
            wanted = set(list(wanted)[:10])

            items: list[dict] = []
            for m, s in sorted(wanted):
                quote = resolve_quote(snapshot, m, s)
                if quote is None:
                    items.append({"market": m, "symbol": s, "bars": [],
                                  "missing": "标的不在快照中"})
                    continue
                bars = load_bars(snapshot, cfg, m, s, quote)
                items.append({
                    "market": m, "symbol": s,
                    "name": quote.get("name"), "bars": bars, "missing": None,
                })

            as_of = None
            try:
                as_of = snapshot.quotes().get("as_of")
            except SnapshotMissing:
                pass
            try:
                return timed_evaluate(lambda: evaluate_portfolio(
                    meta, items=items, cost_model=cost_model, as_of=as_of,
                ))
            except Exception as exc:  # noqa: BLE001 - 端点兜底：error 信封，不泄露半成品
                return _error_strategy(meta, exc, target=None, as_of=as_of,
                                       engine="core.在线策略_v1+core.成本口径_v1")

        # ---- 单标的求值 ----------------------------------------------------
        if not market or not symbol:
            return unavailable_result(
                meta,
                "缺少 market/symbol 查询参数（组合回放可改用 symbols）",
                target=target_dict(None, None, None),
            )

        key_market, key_symbol = service.canonical_symbol(market, symbol)
        quote = resolve_quote(snapshot, market, symbol)
        target = target_dict(key_market, key_symbol, (quote or {}).get("name"))
        if quote is None:
            return unavailable_result(
                meta,
                f"标的不在快照中：{key_market}:{key_symbol}",
                target=target,
            )

        bars = load_bars(snapshot, cfg, key_market, key_symbol, quote)
        as_of = quote.get("as_of")
        try:
            as_of = as_of or snapshot.quotes().get("as_of")
        except SnapshotMissing:
            pass

        engine_name = {
            "trend_decision": "webapi.decision.decision_card",
            "turtle_breakout": "core.在线策略_v1(breakout)",
            "ema_trend": "data.indicators.ema_metrics",
        }.get(strategy_id, "unknown")

        try:
            if strategy_id == "trend_decision":
                try:
                    fundamentals_doc = fundamentals_panel(
                        key_market, key_symbol,
                        load_fundamentals(cfg.fundamentals_path),
                        snapshot.quote_rows(),
                    )
                except FundamentalsMissing:
                    fundamentals_doc = None
                return timed_evaluate(lambda: evaluate_trend(
                    meta, market=key_market, symbol=key_symbol, quote=quote,
                    bars=bars, as_of=as_of, fundamentals=fundamentals_doc,
                ))
            if strategy_id == "turtle_breakout":
                return timed_evaluate(lambda: evaluate_turtle(
                    meta, market=key_market, symbol=key_symbol, quote=quote,
                    bars=bars, as_of=as_of,
                ))
            if strategy_id == "ema_trend":
                return timed_evaluate(lambda: evaluate_ema(
                    meta, market=key_market, symbol=key_symbol, quote=quote,
                    bars=bars, as_of=as_of,
                ))
            return unavailable_result(
                meta, f"注册表策略 {strategy_id} 没有服务端求值器",
                target=target, as_of=as_of, engine=engine_name,
            )
        except Exception as exc:  # noqa: BLE001 - 内部异常→error，绝不返回半成品数字
            return _error_strategy(meta, exc, target=target, as_of=as_of, engine=engine_name)

    frontend_dir: Path = resolved.frontend_dir
    if frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")

    return app


app = create_app()
