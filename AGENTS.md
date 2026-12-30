# 测试取舍

下面这些不是重要测试。测试、整理变更或继续改代码时直接删除，不要修复、不要保留，也不要为了让它们通过去改产品代码。

`src/inv_trend/webapi/` 里的 `settings.py`、`snapshot.py`、`strategies.py` 是运行代码，不在此列。

## 删除名单

- `tests/test_静态展示.py`
- `tests/test_站点骨架.py`
- `tests/test_architecture_boundaries.py`
- `tests/test_daily_signals.py`
- `tests/test_us_trend_alerts.py`
- `tests/unit/test_成本口径_v1.py`
- `tests/unit/test_持仓桥接_v1.py`
- `tests/unit/test_持仓台账_v1.py`
- `tests/unit/test_调度_v1.py`
- `tests/unit/test_告警去重_v1.py`
- `tests/unit/test_在线算法改进_v1.py`
- `tests/unit/test_组合风控既有持仓_v1.py`
- `tests/unit/test_chinext_dividend_ratio_v1.py`
- `tests/unit/test_cli_positions_ops_v1.py`
- `tests/unit/test_daily_module_shells.py`
- `tests/unit/test_daily_stages_v3.py`
- `tests/unit/test_data_pipeline_reusable_v1.py`
- `tests/unit/test_data_pipeline_scale_v1.py`
- `tests/unit/test_decision_judgement_rules.py`
- `tests/unit/test_ema_metrics_v1.py`
- `tests/unit/test_index_reversal_basis_v1.py`
- `tests/unit/test_json_write_allowlist.py`
- `tests/unit/test_ops_events_cli_v1.py`
- `tests/unit/test_valuation_references_v1.py`
- `tests/webapi/test_api_endpoints.py`
- `tests/webapi/test_cockpit_bootstrap_v1.py`
- `tests/webapi/test_fundamentals_decision_v1.py`
- `tests/webapi/test_portfolio_view_v1.py`
- `tests/webapi/test_snapshot_artifact.py`
- `tests/webapi/test_snapshot_store.py`
- `tests/webapi/test_strategies_v1.py`
- `tests/webapi/test_symbol_canonical_v1.py`
- `tests/webapi/test_symbol_routing_v1.py`

未列入的测试仍然保留，并继续由 `python -m pytest` 收集。
