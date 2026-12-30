"""可复用的数据管理流水线通用模板与批处理编排器。

定位（不新增包级依赖边，完全位于 ``inv_trend.data.pipeline`` 子包内）：
- 在既有 ``契约_v1``（``acquire → transform → persist → read``）之上，提供
  **数据集无关** 的可复用构建块，让新增行情源/资产池/快照/基本面流水线时
  只需组合纯函数步骤与轻适配器，而无需重复编写 4 个端口类与批处理容错。
- 不修改现有 ``bars`` 链路（``行情阶段_v1.py``）与 ``HistoricalDataService`` 的
  任何行为；所有现有导出保持不变。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from time import perf_counter
from typing import Any, Callable, Iterable, Mapping, Sequence

import pandas as pd

from .契约_v1 import (
    AcquireOutcome,
    DatasetKey,
    PipelineContext,
    PipelineSpec,
    PublicationOutcome,
    TransformOutcome,
)
from .流水线_v1 import MarketDataPipeline

# ---------------------------------------------------------------------------
# 类型别名
# ---------------------------------------------------------------------------

DataFrameTransformStep = Callable[[pd.DataFrame, PipelineContext], pd.DataFrame]
AcquireFn = Callable[[PipelineContext], AcquireOutcome]
TransformFn = Callable[[AcquireOutcome, PipelineContext], TransformOutcome]
PersistFn = Callable[[TransformOutcome, PipelineContext], PublicationOutcome]
ReadFn = Callable[..., pd.DataFrame]
DataFrameFetcher = Callable[[PipelineContext], pd.DataFrame]
DataFrameWriter = Callable[[pd.DataFrame, PipelineContext, TransformOutcome], Any]
DataFrameReader = Callable[..., pd.DataFrame]


# ---------------------------------------------------------------------------
# 通用可组合纯转换步骤（无副作用、可独立单测与跨资产复用）
# ---------------------------------------------------------------------------


def standardize_columns_step(
    rename_map: Mapping[str, str] | None = None,
    *,
    lowercase: bool = True,
    strip: bool = True,
) -> DataFrameTransformStep:
    """标准化列名（去首尾空白、可选转小写、可选别名映射）。"""

    def _norm(name: str) -> str:
        if strip:
            name = name.strip()
        if lowercase:
            name = name.lower()
        return name

    mapping = {_norm(str(key)): value for key, value in dict(rename_map or {}).items()}

    def _step(frame: pd.DataFrame, context: PipelineContext) -> pd.DataFrame:
        del context
        out = frame.copy()
        columns = [_norm(str(col)) for col in out.columns]
        columns = [mapping.get(name, name) for name in columns]
        duplicates = sorted({name for name in columns if columns.count(name) > 1})
        if duplicates:
            raise ValueError(f"column rename produced duplicates: {duplicates}")
        out.columns = columns
        return out

    return _step


def ensure_utc_timestamp_step(
    column: str = "timestamp",
    *,
    candidates: Sequence[str] = ("date", "datetime", "time", "open_time"),
    assume_tz: str = "UTC",
    drop_invalid: bool = True,
) -> DataFrameTransformStep:
    """确保时间列存在且为 tz-aware UTC 时间戳。"""

    def _siblings(frame: pd.DataFrame, name: str) -> list[str]:
        target = str(name).strip().casefold()
        return [str(col) for col in frame.columns if str(col).strip().casefold() == target]

    def _one(frame: pd.DataFrame, name: str) -> str | None:
        matches = _siblings(frame, name)
        if len(matches) > 1:
            raise ValueError(f"ambiguous timestamp column {name!r}: {matches}")
        return matches[0] if matches else None

    def _step(frame: pd.DataFrame, context: PipelineContext) -> pd.DataFrame:
        del context
        out = frame.copy()
        actual = _one(out, column)
        if actual is not None:
            if actual != column:
                out = out.rename(columns={actual: column})
        else:
            for candidate in candidates:
                actual = _one(out, candidate)
                if actual is not None:
                    out[column] = out[actual]
                    break
            else:
                raise ValueError(f"missing timestamp column: {column!r} (candidates={tuple(candidates)})")
        stamps = pd.to_datetime(out[column], errors="coerce")
        if stamps.dt.tz is None:
            stamps = stamps.dt.tz_localize(assume_tz, ambiguous="NaT", nonexistent="NaT")
        out[column] = stamps.dt.tz_convert("UTC")
        if drop_invalid:
            out = out.loc[out[column].notna()].copy()
        return out

    return _step


def coerce_numeric_step(
    columns: Sequence[str],
    *,
    errors: str = "coerce",
) -> DataFrameTransformStep:
    """将指定数值列统一转为 numeric 类型（仅处理实际存在的列）。"""

    cols = tuple(columns)

    def _step(frame: pd.DataFrame, context: PipelineContext) -> pd.DataFrame:
        del context
        out = frame.copy()
        for col in cols:
            if col in out.columns:
                out[col] = pd.to_numeric(out[col], errors=errors)
        return out

    return _step


def require_columns_step(required: Sequence[str]) -> DataFrameTransformStep:
    """校验必需列齐全；缺失时抛出明确 ValueError。"""

    needed = set(required)

    def _step(frame: pd.DataFrame, context: PipelineContext) -> pd.DataFrame:
        missing = sorted(needed - set(frame.columns))
        if missing:
            raise ValueError(
                f"pipeline {context.kind!r} ({context.key.symbol}/{context.key.timeframe}) "
                f"missing required columns: {missing}"
            )
        return frame

    return _step


def drop_duplicate_keys_step(
    subset: Sequence[str] = ("timestamp",),
    *,
    keep: str = "last",
) -> DataFrameTransformStep:
    """按主键去重（默认按 ``timestamp`` 保留最新记录）。"""

    keys = tuple(subset)

    def _step(frame: pd.DataFrame, context: PipelineContext) -> pd.DataFrame:
        del context
        missing = [col for col in keys if col not in frame.columns]
        if missing:
            raise ValueError(f"drop_duplicate_keys_step missing columns: {missing}")
        return frame.drop_duplicates(subset=list(keys), keep=keep).copy()

    return _step


def sort_by_step(
    columns: Sequence[str] = ("timestamp",),
    *,
    ascending: bool = True,
) -> DataFrameTransformStep:
    """按指定列排序并重置整数索引。"""

    cols = tuple(columns)

    def _step(frame: pd.DataFrame, context: PipelineContext) -> pd.DataFrame:
        del context
        missing = [col for col in cols if col not in frame.columns]
        if missing:
            raise ValueError(f"sort_by_step missing columns: {missing}")
        return frame.sort_values(list(cols), ascending=ascending).reset_index(drop=True)

    return _step


def compose_transforms(*steps: DataFrameTransformStep) -> DataFrameTransformStep:
    """将多个纯 DataFrame 转换步骤按序组合为单一转换函数。"""

    chain = tuple(steps)

    def _composed(frame: pd.DataFrame, context: PipelineContext) -> pd.DataFrame:
        current = frame
        for step in chain:
            current = step(current, context)
        return current

    return _composed


def _utc_bound(value: datetime) -> pd.Timestamp:
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        return stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC")


# ---------------------------------------------------------------------------
# 轻量内存存储（用于单测、干跑、原型复用，不触碰正式 data/ 或 processed_data/）
# ---------------------------------------------------------------------------


@dataclass
class InMemoryDatasetStore:
    """按 ``(kind, symbol, timeframe)`` 保存处理后 DataFrame 的内存存储。"""

    _frames: dict[tuple[str, str, str], pd.DataFrame] = field(default_factory=dict)
    _versions: dict[tuple[str, str, str], str] = field(default_factory=dict)

    @staticmethod
    def _slot(kind: str, key: DatasetKey) -> tuple[str, str, str]:
        return (str(kind), str(key.symbol).upper(), str(key.timeframe).upper())

    def write(
        self, frame: pd.DataFrame, context: PipelineContext, transformed: TransformOutcome
    ) -> dict[str, Any]:
        slot = self._slot(context.kind, context.key)
        self._frames[slot] = frame.copy()
        self._versions[slot] = str(transformed.dataset_version)
        return {
            "kind": context.kind,
            "symbol": slot[1],
            "timeframe": slot[2],
            "run_id": context.run_id,
            "rows": int(len(frame)),
            "dataset_version": transformed.dataset_version,
        }

    def _lookup(self, key: DatasetKey, kind: str) -> tuple[tuple[str, str, str], pd.DataFrame]:
        if kind:
            slot = self._slot(kind, key)
            frame = self._frames.get(slot)
            if frame is None:
                raise KeyError(f"dataset not found in memory store: {key.symbol}/{key.timeframe}")
            return slot, frame
        symbol = str(key.symbol).upper()
        timeframe = str(key.timeframe).upper()
        matches = [
            (slot, value)
            for slot, value in self._frames.items()
            if slot[1] == symbol and slot[2] == timeframe
        ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise KeyError(f"dataset not found in memory store: {key.symbol}/{key.timeframe}")
        raise KeyError(f"ambiguous dataset {key.symbol}/{key.timeframe}; pass kind")

    def read(
        self,
        key: DatasetKey,
        *,
        kind: str = "",
        version: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        **_: Any,
    ) -> pd.DataFrame:
        slot, frame = self._lookup(key, kind)
        if version is not None and self._versions.get(slot) != version:
            raise KeyError(
                f"dataset version {version!r} not found for {key.symbol}/{key.timeframe}"
            )
        out = frame.copy()
        if "timestamp" in out.columns and (start is not None or end is not None):
            stamps = pd.to_datetime(out["timestamp"], utc=True, errors="coerce")
            mask = pd.Series(True, index=out.index)
            if start is not None:
                mask &= stamps >= _utc_bound(start)
            if end is not None:
                mask &= stamps <= _utc_bound(end)
            out = out.loc[mask]
        return out.reset_index(drop=True)

    def keys(self) -> tuple[tuple[str, str, str], ...]:
        return tuple(sorted(self._frames))


# ---------------------------------------------------------------------------
# 函数式端口适配器（严格实现 契约_v1 的 4 个 Protocol）
# ---------------------------------------------------------------------------


class CallableAcquireAdapter:
    """将普通函数包装为 ``DataAcquirePort``。"""

    def __init__(self, kind: str, fn: AcquireFn) -> None:
        self.kind = str(kind)
        self._fn = fn

    def acquire(self, context: PipelineContext) -> AcquireOutcome:
        return self._fn(context)


class CallableTransformAdapter:
    """将普通函数包装为 ``DataTransformPort``。"""

    def __init__(self, fn: TransformFn) -> None:
        self._fn = fn

    def transform(self, acquired: AcquireOutcome, context: PipelineContext) -> TransformOutcome:
        return self._fn(acquired, context)


class CallablePersistAdapter:
    """将普通函数包装为 ``DataPersistPort``。"""

    def __init__(self, fn: PersistFn) -> None:
        self._fn = fn

    def persist(self, transformed: TransformOutcome, context: PipelineContext) -> PublicationOutcome:
        return self._fn(transformed, context)


class CallableReadAdapter:
    """将普通函数包装为 ``DataReadPort``。"""

    def __init__(self, fn: ReadFn) -> None:
        self._fn = fn

    def read(
        self,
        key: DatasetKey,
        *,
        version: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        adjusted: bool = True,
        completed_only: bool = True,
        allow_research: bool = False,
        allow_legacy: bool = False,
        min_quality_score: float = 50.0,
    ) -> pd.DataFrame:
        return self._fn(
            key,
            version=version,
            start=start,
            end=end,
            adjusted=adjusted,
            completed_only=completed_only,
            allow_research=allow_research,
            allow_legacy=allow_legacy,
            min_quality_score=min_quality_score,
        )


def build_callable_spec(
    kind: str,
    *,
    acquire_fn: AcquireFn,
    transform_fn: TransformFn,
    persist_fn: PersistFn,
    read_fn: ReadFn,
    rule_version: str = "",
) -> PipelineSpec:
    """用 4 个普通函数快速拼装 ``PipelineSpec``。"""

    return PipelineSpec(
        kind=str(kind),
        acquire=CallableAcquireAdapter(kind, acquire_fn),
        transform=CallableTransformAdapter(transform_fn),
        persist=CallablePersistAdapter(persist_fn),
        read=CallableReadAdapter(read_fn),
        rule_version=rule_version,
    )


def build_dataframe_spec(
    kind: str,
    fetcher: DataFrameFetcher,
    *,
    transforms: Sequence[DataFrameTransformStep] = (),
    writer: DataFrameWriter | None = None,
    reader: DataFrameReader | None = None,
    rule_version: str = "generic-1.0",
) -> PipelineSpec:
    """面向常见「抓取 DataFrame → 纯函数转换 → 落盘 → 读取」场景的一站式工厂。

    未显式传入 ``writer`` / ``reader`` 时，默认使用进程内 ``InMemoryDatasetStore``，
    便于原型验证、干跑与单测，不会写入正式 ``data/`` 或 ``processed_data/``。
    """

    store = InMemoryDatasetStore() if writer is None and reader is None else None
    actual_writer = writer or (store.write if store is not None else None)
    actual_reader = reader or (
        (lambda key, **kw: store.read(key, kind=kind, **kw)) if store is not None else None
    )
    if actual_writer is None or actual_reader is None:
        raise ValueError("build_dataframe_spec requires both writer and reader (or neither)")

    pipeline_transform = compose_transforms(*transforms) if transforms else (lambda df, _ctx: df.copy())

    def _acquire(context: PipelineContext) -> AcquireOutcome:
        raw_frame = fetcher(context)
        if not isinstance(raw_frame, pd.DataFrame):
            raise TypeError(
                f"fetcher for pipeline {kind!r} must return pandas.DataFrame, got {type(raw_frame).__name__}"
            )
        return AcquireOutcome(provider_result=raw_frame)  # type: ignore[arg-type]

    def _transform(acquired: AcquireOutcome, context: PipelineContext) -> TransformOutcome:
        raw_frame = acquired.provider_result
        if not isinstance(raw_frame, pd.DataFrame):
            raise TypeError(
                f"expected DataFrame in AcquireOutcome.provider_result for {kind!r}"
            )
        clean = pipeline_transform(raw_frame, context)
        version = f"{kind}:{context.key.symbol}:{context.key.timeframe}:{context.run_id}"
        return TransformOutcome(
            normalized=raw_frame,
            clean=clean,
            merged=clean,
            dataset_version=version,
            request_id=context.run_id,
            status="READY",
            publishable=True,
            complete_count=int(len(clean)),
        )

    def _persist(transformed: TransformOutcome, context: PipelineContext) -> PublicationOutcome:
        frame = transformed.merged if transformed.merged is not None else transformed.clean
        if frame is None:
            raise ValueError(f"transform produced no DataFrame for {kind!r}")
        manifest = actual_writer(frame, context, transformed)
        return PublicationOutcome(
            manifest=manifest,
            status="PUBLISHED",
            publishable=True,
        )

    return build_callable_spec(
        kind,
        acquire_fn=_acquire,
        transform_fn=_transform,
        persist_fn=_persist,
        read_fn=actual_reader,
        rule_version=rule_version,
    )


# ---------------------------------------------------------------------------
# 可复用批处理运行器（单标的失败隔离 + 耗时 + 结构化汇总报告）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PipelineRunReport:
    """单个 ``DatasetKey`` 的执行结果摘要。"""

    kind: str
    symbol: str
    timeframe: str
    status: str  # "ok" | "failed" | "skipped"
    duration_ms: float
    manifest: Any = None
    error_type: str = ""
    error_message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "status": self.status,
            "duration_ms": round(self.duration_ms, 2),
            "error_type": self.error_type,
            "error_message": self.error_message,
        }


@dataclass(frozen=True)
class BatchRunReport:
    """批量执行汇总报告（成功数、失败数与逐条明细）。"""

    kind: str
    total: int
    succeeded: int
    failed: int
    results: tuple[PipelineRunReport, ...]

    @property
    def ok_results(self) -> tuple[PipelineRunReport, ...]:
        return tuple(item for item in self.results if item.status == "ok")

    @property
    def failed_results(self) -> tuple[PipelineRunReport, ...]:
        return tuple(item for item in self.results if item.status == "failed")

    @property
    def skipped(self) -> int:
        return sum(1 for item in self.results if item.status == "skipped")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "total": self.total,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "skipped": self.skipped,
            "results": [item.to_dict() for item in self.results],
        }


def run_batch(
    pipeline: MarketDataPipeline,
    keys: Iterable[DatasetKey],
    start: datetime,
    end: datetime,
    *,
    retries: int = 3,
    on_error: str = "continue",
    progress: Callable[[PipelineRunReport], None] | None = None,
) -> BatchRunReport:
    """对多个 ``DatasetKey`` 复用同一条 ``MarketDataPipeline`` 批量执行 ``ingest``。

    - ``on_error="continue"``：单条失败不中断批次，错误信息完整记录在 ``BatchRunReport.failed_results``。
    - ``on_error="raise"``：遇到首个失败立即抛出原始异常。
    """

    if on_error not in {"continue", "raise"}:
        raise ValueError(f"on_error must be 'continue' or 'raise', got {on_error!r}")

    items: list[PipelineRunReport] = []
    for key in keys:
        t0 = perf_counter()
        try:
            manifest = pipeline.ingest(key, start, end, retries=retries)
            report = PipelineRunReport(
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
            report = PipelineRunReport(
                kind=pipeline.spec.kind,
                symbol=key.symbol,
                timeframe=key.timeframe,
                status="failed",
                duration_ms=(perf_counter() - t0) * 1000.0,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
        items.append(report)
        if progress is not None:
            progress(report)

    succeeded = sum(1 for item in items if item.status == "ok")
    failed = len(items) - succeeded
    return BatchRunReport(
        kind=pipeline.spec.kind,
        total=len(items),
        succeeded=succeeded,
        failed=failed,
        results=tuple(items),
    )


__all__ = [
    "BatchRunReport",
    "CallableAcquireAdapter",
    "CallablePersistAdapter",
    "CallableReadAdapter",
    "CallableTransformAdapter",
    "DataFrameTransformStep",
    "InMemoryDatasetStore",
    "PipelineRunReport",
    "build_callable_spec",
    "build_dataframe_spec",
    "coerce_numeric_step",
    "compose_transforms",
    "drop_duplicate_keys_step",
    "ensure_utc_timestamp_step",
    "require_columns_step",
    "run_batch",
    "sort_by_step",
    "standardize_columns_step",
]
