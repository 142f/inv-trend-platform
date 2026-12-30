"""Use-case orchestration boundaries for daily scans and backtests."""

import warnings

from .daily.legacy_service import DailyMarketScanService
from .daily.run_contract import DEFAULT_BOOTSTRAP_DAYS, DailyMarketScanResult
from .backtest.single import BacktestRun, BacktestService as _SingleRunBacktestService
from .detector_scan_service import DetectorScanService, ScanResult
from .detector_scan_workflow import DetectorScanOutcome, DetectorScanWorkflow
from .detector_service import DetectorRun, DetectorService
from .daily_models import DataUpdateResult, StrategyScreeningResult, TrendDecisionResult
from .daily import (
    DailyArtifactPublication,
    DailyDataUpdateService,
    ExecutionContext,
    StrategyScreeningService,
    TrendDecisionService,
)
from inv_trend.adapters.daily.artifact_publisher import DailyRunArtifactWriter
from .daily.workflow import DailyWorkflow
from .strategy_config import (
    DailyChecksConfig,
    ResolvedRunConfig,
    TrendDecisionConfig,
    load_resolved_run_config,
)
from .asset_config import load_detector_asset_configs
from .契约映射 import DetectorSettings, ExecutionSettings, to_asset_spec, to_detector_asset
from .backtest import (
    BacktestBatchResult,
    BacktestBatchService,
    BacktestPlan,
    BacktestReportModel,
    BacktestSourceBundle,
    StrategyBacktestService,
)


class BacktestService(_SingleRunBacktestService):
    """单次回测兼容入口。新代码用 BacktestBatchService。"""

    def __init__(self, *args: object, **kwargs: object) -> None:
        warnings.warn(
            "BacktestService is deprecated; use BacktestBatchService from "
            "inv_trend.application.backtest",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(*args, **kwargs)


__all__ = [
    "BacktestRun", "BacktestService", "DEFAULT_BOOTSTRAP_DAYS", "DailyMarketScanResult", "DailyMarketScanService",
    "DetectorRun", "DetectorService", "DetectorScanOutcome", "DetectorScanService",
    "DetectorScanWorkflow", "ScanResult",
    "DataUpdateResult", "StrategyScreeningResult", "TrendDecisionResult",
    "DailyDataUpdateService", "StrategyScreeningService", "TrendDecisionService", "ExecutionContext",
    "DailyArtifactPublication", "DailyRunArtifactWriter", "DailyWorkflow",
    "DailyChecksConfig", "TrendDecisionConfig", "ResolvedRunConfig", "load_resolved_run_config",
    "load_detector_asset_configs",
    "DetectorSettings", "ExecutionSettings", "to_detector_asset", "to_asset_spec",
    "BacktestBatchResult", "BacktestBatchService", "BacktestPlan",
    "BacktestReportModel", "BacktestSourceBundle", "StrategyBacktestService",
]
