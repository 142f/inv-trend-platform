"""规模化与可复用的数据流水线批量编排器（``inv_trend.data.pipeline`` 子包）。

职责（零新增包级依赖边，不改既有 ``bars`` 链路）：
- 从既有 YAML/JSON 资产池（``config/universes/``）解析去重后的 ``DatasetKey`` 集合；
- 支持并发执行（``ThreadPoolExecutor``）、单标的失败隔离、结果顺序保持；
- 支持断点续跑（checkpoint 原子落盘 + ``resume=True`` 跳过已完成标的）；
- 支持多资产池/多流水线任务编排（``PipelineJob`` + ``run_pipeline_jobs``）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from time import perf_counter
from typing import Any, Callable, Iterable, Sequence

import yaml

from .契约_v1 import DatasetKey
from .流水线_v1 import MarketDataPipeline
from .通用模板_v1 import BatchRunReport, PipelineRunReport

_CHECKPOINT_VERSION = 1


def _slot_key(kind: str, key: DatasetKey) -> str:
    return f"{kind}|{key.symbol.upper()}|{key.timeframe.upper()}"


def load_universe_keys(
    path: str | Path,
    *,
    timeframe: str = "D1",
    symbol_field: str = "symbol",
    exclude_stablecoins: bool = False,
    market_filter: str | None = None,
    limit: int | None = None,
) -> tuple[DatasetKey, ...]:
    """从 YAML/JSON 资产池文件解析去重后的 ``DatasetKey`` 列表。

    兼容仓库内 ``config/universes/*.yaml`` 与 ``*.json`` 的 ``members`` 结构。
    """

    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"universe file not found: {target}")
    raw_text = target.read_text(encoding="utf-8")
    suffix = target.suffix.lower()
    if suffix in {".yaml", ".yml"}:
        payload = yaml.safe_load(raw_text)
    elif suffix == ".json":
        payload = json.loads(raw_text)
    else:
        raise ValueError(f"unsupported universe file format: {target.suffix!r}")

    if not isinstance(payload, dict) or not isinstance(payload.get("members"), list):
        raise ValueError(f"universe file must be a mapping with a 'members' list: {target}")

    seen: set[tuple[str, str]] = set()
    keys: list[DatasetKey] = []
    tf = str(timeframe).upper()
    wanted_market = str(market_filter).upper() if market_filter else None

    for row in payload["members"]:
        if not isinstance(row, dict):
            continue
        if exclude_stablecoins and bool(row.get("is_stablecoin", False)):
            continue
        if wanted_market is not None:
            row_market = str(row.get("market") or "").upper()
            if row_market != wanted_market:
                continue
        raw_symbol = row.get(symbol_field)
        if not raw_symbol:
            continue
        symbol = str(raw_symbol).strip().upper()
        if not symbol:
            continue
        pair = (symbol, tf)
        if pair in seen:
            continue
        seen.add(pair)
        keys.append(DatasetKey(symbol=symbol, timeframe=tf))
        if limit is not None and len(keys) >= limit:
            break

    return tuple(keys)


def load_checkpoint(path: str | Path) -> set[str]:
    """读取已完成任务的 checkpoint 键集合；文件不存在时返回空集合。"""

    target = Path(path)
    if not target.is_file():
        return set()
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"checkpoint must be a JSON object: {target}")
    completed = data.get("completed", [])
    if not isinstance(completed, list):
        raise ValueError(f"checkpoint 'completed' must be a list: {target}")
    return {str(item) for item in completed}


def save_checkpoint(path: str | Path, completed: Iterable[str]) -> None:
    """以临时文件 + ``os.replace`` 原子写入 checkpoint。"""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    payload = {
        "schema_version": _CHECKPOINT_VERSION,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "completed": sorted({str(item) for item in completed}),
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)


def run_batch_concurrent(
    pipeline: MarketDataPipeline,
    keys: Iterable[DatasetKey],
    start: datetime,
    end: datetime,
    *,
    max_workers: int = 4,
    retries: int = 3,
    on_error: str = "continue",
    checkpoint_path: str | Path | None = None,
    resume: bool = False,
    progress: Callable[[PipelineRunReport], None] | None = None,
) -> BatchRunReport:
    """并发批量执行同一条 ``MarketDataPipeline``，支持失败隔离与断点续跑。

    - 输出 ``BatchRunReport.results`` 严格保持输入 ``keys`` 顺序。
    - ``resume=True`` 且指定 ``checkpoint_path`` 时，跳过 checkpoint 中已完成的键。
    """

    if max_workers < 1:
        raise ValueError("max_workers must be >= 1")
    if on_error not in {"continue", "raise"}:
        raise ValueError(f"on_error must be 'continue' or 'raise', got {on_error!r}")

    ordered_keys = list(keys)
    completed = load_checkpoint(checkpoint_path) if (resume and checkpoint_path) else set()
    pending: list[tuple[int, DatasetKey]] = []
    results: list[PipelineRunReport | None] = [None] * len(ordered_keys)

    def _flush() -> None:
        if checkpoint_path is not None and completed:
            save_checkpoint(checkpoint_path, completed)

    def _accept(idx: int, key: DatasetKey, report: PipelineRunReport) -> None:
        if results[idx] is not None:
            return
        results[idx] = report
        if report.status == "ok":
            completed.add(_slot_key(pipeline.spec.kind, key))
            _flush()
        if progress is not None:
            progress(report)

    for idx, key in enumerate(ordered_keys):
        if _slot_key(pipeline.spec.kind, key) in completed:
            _accept(
                idx,
                key,
                PipelineRunReport(
                    kind=pipeline.spec.kind,
                    symbol=key.symbol,
                    timeframe=key.timeframe,
                    status="skipped",
                    duration_ms=0.0,
                ),
            )
        else:
            pending.append((idx, key))

    def _run_one(key: DatasetKey) -> PipelineRunReport:
        t0 = perf_counter()
        try:
            manifest = pipeline.ingest(key, start, end, retries=retries)
            return PipelineRunReport(
                kind=pipeline.spec.kind,
                symbol=key.symbol,
                timeframe=key.timeframe,
                status="ok",
                duration_ms=(perf_counter() - t0) * 1000.0,
                manifest=manifest,
            )
        except Exception as exc:
            if on_error == "raise":
                raise
            return PipelineRunReport(
                kind=pipeline.spec.kind,
                symbol=key.symbol,
                timeframe=key.timeframe,
                status="failed",
                duration_ms=(perf_counter() - t0) * 1000.0,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )

    finished = False
    try:
        if pending:
            workers = min(max_workers, len(pending))
            if workers == 1:
                for idx, key in pending:
                    _accept(idx, key, _run_one(key))
            else:
                caught: Exception | None = None
                future_map: dict = {}
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    future_map = {pool.submit(_run_one, key): (idx, key) for idx, key in pending}
                    try:
                        for future in as_completed(future_map):
                            idx, key = future_map[future]
                            _accept(idx, key, future.result())
                    except Exception as exc:
                        caught = exc
                        for future in future_map:
                            future.cancel()
                if caught is not None:
                    for future, (idx, key) in future_map.items():
                        if future.cancelled() or not future.done() or future.exception() is not None:
                            continue
                        _accept(idx, key, future.result())
                    raise caught
        finished = True
    finally:
        if checkpoint_path is not None and (finished or completed):
            save_checkpoint(checkpoint_path, completed)

    if any(item is None for item in results):
        raise RuntimeError("batch results incomplete")
    final_results = tuple(results)
    succeeded = sum(1 for item in final_results if item.status == "ok")
    failed = sum(1 for item in final_results if item.status == "failed")
    return BatchRunReport(
        kind=pipeline.spec.kind,
        total=len(final_results),
        succeeded=succeeded,
        failed=failed,
        results=final_results,
    )


@dataclass(frozen=True)
class PipelineJob:
    """可复用的单批次流水线任务描述（支持多资产池串联）。"""

    name: str
    pipeline: MarketDataPipeline
    keys: Sequence[DatasetKey]
    start: datetime
    end: datetime
    max_workers: int = 4
    retries: int = 3
    checkpoint_path: str | Path | None = None
    resume: bool = False


def run_pipeline_jobs(
    jobs: Iterable[PipelineJob],
    *,
    on_error: str = "continue",
    progress: Callable[[str, PipelineRunReport], None] | None = None,
) -> dict[str, BatchRunReport]:
    """按序编排多个 ``PipelineJob``，返回 ``{job_name: BatchRunReport}``。"""

    reports: dict[str, BatchRunReport] = {}
    for job in jobs:
        if job.name in reports:
            raise ValueError(f"duplicate pipeline job name: {job.name!r}")
        cb = (lambda rep, name=job.name: progress(name, rep)) if progress is not None else None
        reports[job.name] = run_batch_concurrent(
            job.pipeline,
            job.keys,
            job.start,
            job.end,
            max_workers=job.max_workers,
            retries=job.retries,
            on_error=on_error,
            checkpoint_path=job.checkpoint_path,
            resume=job.resume,
            progress=cb,
        )
    return reports


__all__ = [
    "PipelineJob",
    "load_checkpoint",
    "load_universe_keys",
    "run_batch_concurrent",
    "run_pipeline_jobs",
    "save_checkpoint",
]
