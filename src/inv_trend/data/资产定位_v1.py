"""processed_data 统一资产定位器 v1。

新布局（优先）：
- ``lake/<source>/<symbol>/<timeframe>.csv``：唯一数据集仓库；
- ``packages/<name>.json``：研究包/窗口清单（引用 lake 数据集 + 窗口参数，不存副本）；
- ``catalog/catalog_v1.json``：统一索引；``catalog/migration_map_v1.csv``：旧路径 → 新目标映射。

旧布局（cleaned/ backtest_ready/ _archive_*）保留为兼容视图：旧路径仍可直接读取；
当旧路径缺失时，按迁移映射回退到新 lake/package，保证历史调用方不中断。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

CATALOG_PATH = "catalog/catalog_v1.json"
MIGRATION_PATH = "catalog/migration_map_v1.csv"
PACKAGES_DIR = "packages"
VALUE_COLUMNS = ["open", "high", "low", "close", "volume", "spread"]
FRAME_COLUMNS = ["date", "symbol", "open", "high", "low", "close", "volume", "spread", "source", "timeframe"]


class ProcessedDataLocator:
    """processed_data 新旧布局统一读取入口。"""

    def __init__(self, root: str | Path = "processed_data"):
        self.root = Path(root)
        self._catalog: dict | None = None
        self._migration: dict[str, str] | None = None
        self._packages: dict[str, dict] = {}

    # ------------------------------------------------------------------
    # 索引
    # ------------------------------------------------------------------
    def has_catalog(self) -> bool:
        return (self.root / CATALOG_PATH).is_file()

    def catalog(self) -> dict:
        if self._catalog is None:
            path = self.root / CATALOG_PATH
            self._catalog = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return self._catalog

    def stats(self) -> dict:
        return dict(self.catalog().get("stats", {}))

    def list_datasets(self, timeframe: str | None = None, source: str | None = None) -> list[dict]:
        out = []
        for item in self.catalog().get("datasets", []):
            if timeframe and item["timeframe"].upper() != timeframe.upper():
                continue
            if source and item["source"].lower() != source.lower():
                continue
            out.append(item)
        return out

    def get_dataset(self, symbol: str, timeframe: str, source: str | None = None) -> dict | None:
        target = str(symbol).strip().lower()
        tf = str(timeframe).upper()
        for item in self.list_datasets(timeframe=tf, source=source):
            if item["symbol"].lower() == target or Path(item["path"]).stem.lower() == target:
                return item
        return None

    def dataset_path(self, symbol: str, timeframe: str, source: str | None = None) -> Path | None:
        """返回唯一数据集的权威文件路径（lake 优先，缺失时回退旧 cleaned 文件）。"""
        item = self.get_dataset(symbol, timeframe, source)
        if item is None:
            return None
        lake = self.root / item["path"]
        if lake.is_file():
            return lake
        legacy = self.root / item.get("legacy_path", "")
        return legacy if legacy.is_file() else None

    # 兼容旧调用名
    resolve_dataset_path = dataset_path

    def list_packages(self) -> list[dict]:
        return list(self.catalog().get("packages", []))

    def get_package(self, name: str) -> dict:
        if name not in self._packages:
            path = self.root / PACKAGES_DIR / f"{name}.json"
            if not path.is_file():
                raise FileNotFoundError(f"研究包清单不存在: {path}")
            self._packages[name] = json.loads(path.read_text(encoding="utf-8"))
        return self._packages[name]

    def package_refs(self, name: str) -> list[dict]:
        return list(self.get_package(name).get("datasets", []))

    # ------------------------------------------------------------------
    # 读取
    # ------------------------------------------------------------------
    def read_dataset(self, symbol: str, timeframe: str, source: str | None = None,
                     start: str | None = None, end: str | None = None) -> pd.DataFrame:
        path = self.dataset_path(symbol, timeframe, source)
        if path is None:
            raise FileNotFoundError(f"未找到数据集: {symbol} {timeframe} {source or ''}")
        return _read_csv_window(path, start, end)

    def read_package(self, name: str, start: str | None = None, end: str | None = None,
                     symbols: list[str] | None = None) -> pd.DataFrame:
        """按研究包清单从 lake 唯一数据集现算数据帧（等价于旧 backtest_ready 包）。"""
        pkg = self.get_package(name)
        lo = start if start is not None else pkg.get("window", {}).get("start")
        hi = end if end is not None else pkg.get("window", {}).get("end")
        frames = []
        for ref in pkg.get("datasets", []):
            if symbols and ref["symbol"] not in symbols:
                continue
            path = self.root / ref["path"]
            if not path.is_file():
                raise FileNotFoundError(f"研究包 {name} 引用的数据集缺失: {ref['path']}")
            frames.append(_read_csv_window(path, lo, hi))
        if not frames:
            return pd.DataFrame(columns=FRAME_COLUMNS)
        out = pd.concat(frames, ignore_index=True)
        cols = [c for c in FRAME_COLUMNS if c in out.columns]
        return out[cols].sort_values(["symbol", "date"]).reset_index(drop=True)

    # 兼容语义别名
    package_frame = read_package

    # ------------------------------------------------------------------
    # 旧布局兼容 / 迁移映射
    # ------------------------------------------------------------------
    def _load_migration(self) -> dict[str, str]:
        if self._migration is None:
            path = self.root / MIGRATION_PATH
            mapping: dict[str, str] = {}
            if path.is_file():
                df = pd.read_csv(path)
                for _, row in df.iterrows():
                    mapping[str(row["old_path"])] = str(row["new_target"])
            self._migration = mapping
        return self._migration

    @staticmethod
    def _normalize_rel(path_or_rel: str | Path) -> str:
        text = str(path_or_rel).replace("\\", "/")
        marker = "processed_data/"
        if marker in text:
            text = text.split(marker, 1)[1]
        return text.lstrip("/")

    def legacy_to_canonical(self, path_or_rel: str | Path) -> Path | None:
        """旧路径 → 新目标文件路径（可能指向 lake 数据集或 packages 清单）。"""
        rel = self._normalize_rel(path_or_rel)
        target = self._load_migration().get(rel)
        if target is None:
            return None
        return self.root / target

    def legacy_read_path(self, path_or_rel: str | Path) -> Path:
        """旧布局读取兼容：旧文件存在直接用；旧文件缺失时按映射回退到新布局。"""
        rel = self._normalize_rel(path_or_rel)
        direct = self.root / rel
        if direct.is_file():
            return direct
        target = self.legacy_to_canonical(rel)
        if target is not None and target.is_file():
            return target
        raise FileNotFoundError(f"旧路径不存在且无迁移映射: {rel}")

    def legacy_read_frame(self, path_or_rel: str | Path, start: str | None = None,
                          end: str | None = None) -> pd.DataFrame:
        rel = self._normalize_rel(path_or_rel)
        direct = self.root / rel
        if direct.is_file():
            return _read_csv_window(direct, start, end)
        target = self.legacy_to_canonical(rel)
        if target is None or not target.is_file():
            raise FileNotFoundError(f"旧路径不存在且无迁移映射: {rel}")
        if target.suffix.lower() == ".json":
            return self.read_package(target.stem, start=start, end=end)
        return _read_csv_window(target, start, end)

    # ------------------------------------------------------------------
    # 供构建/迁移消费方使用
    # ------------------------------------------------------------------
    def dataset_files(self) -> list[Path]:
        """新布局 lake 下的全部唯一数据集文件（不存在时返回空列表）。"""
        files = []
        for item in self.list_datasets():
            p = self.root / item["path"]
            if p.is_file():
                files.append(p)
        return files

    def cleaned_sources(self) -> list[dict]:
        """原生 cleaned 数据集清单（排除重采样派生），供核心数据集构建器复用。"""
        out = []
        for item in self.list_datasets():
            if item.get("derived_from"):
                continue
            out.append({
                "dataset": item.get("legacy_dataset") or item["source"],
                "source": item["source"],
                "timeframe": item["timeframe"],
                "symbol": item["symbol"],
                "path": str(self.root / item["path"]),
                "legacy_path": item.get("legacy_path"),
                "dataset_id": item["id"],
            })
        return out


# ----------------------------------------------------------------------
# 读取与窗口过滤工具
# ----------------------------------------------------------------------
def _day(value: str | None, end: bool = False):
    if not value:
        return None
    ts = pd.Timestamp(value, tz="UTC")
    if end and len(str(value)) <= 10:
        return ts + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    return ts


def _read_csv_window(path: Path, start: str | None = None, end: str | None = None) -> pd.DataFrame:
    df = pd.read_csv(path)
    df["date"] = pd.to_datetime(df["date"], utc=True)
    lo, hi = _day(start), _day(end, end=True)
    if lo is not None:
        df = df[df["date"] >= lo]
    if hi is not None:
        df = df[df["date"] <= hi]
    return df.reset_index(drop=True)
