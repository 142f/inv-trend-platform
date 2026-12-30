"""数据目录重构（lake / packages / catalog）与统一资产定位器测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import pytest

from inv_trend.data.资产定位_v1 import ProcessedDataLocator

ROOT = Path(__file__).resolve().parents[2]
PROCESSED = ROOT / "processed_data"


def _write_frame(path: Path, symbol: str, dates: list[str], base: float, timeframe: str = "D1", source: str = "mt5") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, d in enumerate(dates):
        price = base + i
        rows.append({
            "date": d, "symbol": symbol, "open": price, "high": price + 1, "low": price - 1,
            "close": price + 0.5, "volume": 100 + i, "spread": 0.1, "source": source, "timeframe": timeframe,
        })
    pd.DataFrame(rows).to_csv(path, index=False)


@pytest.fixture()
def synthetic(tmp_path: Path) -> ProcessedDataLocator:
    root = tmp_path / "processed_data"
    d1 = ["2020-01-02 00:00:00+00:00", "2020-01-03 00:00:00+00:00", "2020-01-06 00:00:00+00:00"]
    d2 = ["2020-01-06 00:00:00+00:00", "2020-01-07 00:00:00+00:00"]
    n = root / "lake/mt5/aaausdc/d1.csv"
    _write_frame(n, "AAAUSDc", d1, 10.0)
    _write_frame(root / "lake/mt5/bbbusdc/d1.csv", "BBBUSDc", d2, 20.0)
    _write_frame(root / "lake/mt5/cccusdc/d1.csv", "CCCUSDc", d1, 30.0)
    # 旧布局：仅保留一个旧文件（aaa），其余缺失用于验证回退
    aaa_legacy = root / "cleaned/data_x/aaausdc_d1_cleaned.csv"
    aaa_legacy.parent.mkdir(parents=True, exist_ok=True)
    pd.read_csv(n).to_csv(aaa_legacy, index=False)    # 研究包（窗口 2020-01-03 起）
    pkg = {
        "package": "demo_pkg", "status": "active", "timeframe": "D1",
        "window": {"start": "2020-01-03", "end": None},
        "datasets": [
            {"ref": "mt5/aaausdc/d1", "path": "lake/mt5/aaausdc/d1.csv", "symbol": "AAAUSDc", "source": "mt5", "timeframe": "D1"},
            {"ref": "mt5/bbbusdc/d1", "path": "lake/mt5/bbbusdc/d1.csv", "symbol": "BBBUSDc", "source": "mt5", "timeframe": "D1"},
        ],
    }
    (root / "packages").mkdir(parents=True, exist_ok=True)
    (root / "packages/demo_pkg.json").write_text(json.dumps(pkg, ensure_ascii=False), encoding="utf-8")
    # 旧 backtest_ready 包文件（等价于按窗口重建）
    old_pkg = root / "backtest_ready/demo_pkg/demo_pkg_backtest_ready.csv"
    old_pkg.parent.mkdir(parents=True, exist_ok=True)
    locator = ProcessedDataLocator(root)
    locator._catalog = {
        "stats": {"unique_datasets": 3},
        "datasets": [
            {"id": "mt5/aaausdc/d1", "source": "mt5", "symbol": "AAAUSDc", "timeframe": "D1",
             "path": "lake/mt5/aaausdc/d1.csv", "legacy_path": "cleaned/data_x/aaausdc_d1_cleaned.csv",
             "legacy_dataset": "data_x", "derived_from": None},
            {"id": "mt5/bbbusdc/d1", "source": "mt5", "symbol": "BBBUSDc", "timeframe": "D1",
             "path": "lake/mt5/bbbusdc/d1.csv", "legacy_path": "cleaned/data_x/bbbusdc_d1_cleaned.csv",
             "legacy_dataset": "data_x", "derived_from": None},
            {"id": "mt5/cccusdc/d1", "source": "mt5", "symbol": "CCCUSDc", "timeframe": "D1",
             "path": "lake/mt5/cccusdc/d1.csv", "legacy_path": "cleaned/metal_tech_core/cccusdc_d1_cleaned.csv",
             "legacy_dataset": "metal_tech_core", "derived_from": "mt5/cccusdc/h4"},
        ],
        "packages": [{"package": "demo_pkg", "status": "active", "path": "packages/demo_pkg.json"}],
    }
    (root / "catalog").mkdir(parents=True, exist_ok=True)
    (root / "catalog/catalog_v1.json").write_text(json.dumps(locator._catalog, ensure_ascii=False), encoding="utf-8")
    pd.DataFrame([
        {"old_path": "cleaned/data_x/aaausdc_d1_cleaned.csv", "new_target": "lake/mt5/aaausdc/d1.csv"},
        {"old_path": "cleaned/data_x/bbbusdc_d1_cleaned.csv", "new_target": "lake/mt5/bbbusdc/d1.csv"},
        {"old_path": "backtest_ready/demo_pkg/demo_pkg_backtest_ready.csv", "new_target": "packages/demo_pkg.json"},
    ]).to_csv(root / "catalog/migration_map_v1.csv", index=False)
    locator._catalog = None
    # 保存旧包，供 read_package 等值比较（此时窗口过滤后应一致）
    return locator


def test_locator_without_catalog_falls_back(tmp_path: Path):
    loc = ProcessedDataLocator(tmp_path / "processed_data")
    assert loc.has_catalog() is False
    assert loc.list_datasets() == []
    assert loc.dataset_files() == []
    assert loc.dataset_path("AAAUSDc", "D1") is None


def test_dataset_lookup_and_window(synthetic: ProcessedDataLocator):
    loc = synthetic
    assert loc.has_catalog() is True
    p = loc.dataset_path("aaausdc", "d1")
    assert p is not None and p.name == "d1.csv" and p.parent.name == "aaausdc"
    df = loc.read_dataset("AAAUSDc", "D1", start="2020-01-03", end="2020-01-03")
    assert len(df) == 1 and df["symbol"].iloc[0] == "AAAUSDc"
    # 来源过滤
    assert loc.get_dataset("AAAUSDc", "D1", source="nasdaq") is None


def test_package_read_and_legacy_fallback(synthetic: ProcessedDataLocator, tmp_path: Path):
    loc = synthetic
    frame = loc.read_package("demo_pkg")
    # AAAUSDc 从 01-03 起 2 行 + BBBUSDc 2 行
    assert len(frame) == 4
    assert list(frame["symbol"]) == ["AAAUSDc", "AAAUSDc", "BBBUSDc", "BBBUSDc"]
    assert list(frame.columns) == ["date", "symbol", "open", "high", "low", "close", "volume", "spread", "source", "timeframe"]
    # 旧路径存在 → 直接读取
    direct = loc.legacy_read_path("cleaned/data_x/aaausdc_d1_cleaned.csv")
    assert direct == loc.root / "cleaned/data_x/aaausdc_d1_cleaned.csv"
    # 旧路径缺失 → 按映射回退到 lake
    assert not (loc.root / "cleaned/data_x/bbbusdc_d1_cleaned.csv").exists()
    fallback = loc.legacy_read_path("D:/Project/x/processed_data/cleaned/data_x/bbbusdc_d1_cleaned.csv")
    assert fallback == loc.root / "lake/mt5/bbbusdc/d1.csv"
    # 旧包路径缺失 → 回退到研究包清单现算
    bt = loc.legacy_read_frame("backtest_ready/demo_pkg/demo_pkg_backtest_ready.csv")
    assert len(bt) == 4
    assert loc.legacy_to_canonical("cleaned/data_x/bbbusdc_d1_cleaned.csv") == loc.root / "lake/mt5/bbbusdc/d1.csv"
    with pytest.raises(FileNotFoundError):
        loc.legacy_read_path("cleaned/unknown/none.csv")


def test_cleaned_sources_exclude_derived(synthetic: ProcessedDataLocator):
    items = synthetic.cleaned_sources()
    ids = [i["dataset_id"] for i in items]
    assert "mt5/cccusdc/d1" not in ids
    assert ids == ["mt5/aaausdc/d1", "mt5/bbbusdc/d1"]


@pytest.mark.skipif(not (PROCESSED / "catalog/catalog_v1.json").is_file(), reason="真实重构产物尚未生成")
def test_real_lake_and_packages():
    loc = ProcessedDataLocator(PROCESSED)
    assert loc.has_catalog()
    stats = loc.stats()
    assert stats["unique_datasets"] == 30
    assert stats["native_datasets"] == 24 and stats["derived_datasets"] == 6
    assert stats["packages"] == 9
    # lake 权威文件与旧 cleaned 兼容文件共享 inode
    lake = loc.dataset_path("XAUUSDc", "H4")
    legacy = PROCESSED / "cleaned/data_2010_xau_btc/data_2010_xau_btc_xauusdc_2018_2026_h4_cleaned.csv"
    assert lake is not None and lake.samefile(legacy)
    # 归档副本同样为硬链接（不删除、不移动）
    archived = PROCESSED / "_archive_mt5_duplicates/cleaned/data_xau_earliest/data_xau_earliest_xauusdc_2018_2026_h4_cleaned.csv"
    assert archived.is_file() and archived.samefile(lake)
    # 研究包现算结果与旧 backtest_ready 逐值一致
    pkg = loc.read_package("data_external_xau_btc")
    old = pd.read_csv(PROCESSED / "_archive_external_subset/backtest_ready/data_external_xau_btc/data_external_xau_btc_external_btcusdt_binance_xauusd_dukas_2005_2026_h4_backtest_ready.csv")
    old["date"] = pd.to_datetime(old["date"], utc=True)
    pkg = pkg.sort_values(["symbol", "date"]).reset_index(drop=True)
    old = old.sort_values(["symbol", "date"]).reset_index(drop=True)
    assert len(pkg) == len(old) == 53713
    for col in ["open", "high", "low", "close", "volume", "spread"]:
        assert (pkg[col].astype(float) - old[col].astype(float)).abs().max() == 0
    assert (pkg["symbol"] == old["symbol"]).all()
    assert (pkg["date"] == old["date"]).all()
    # 迁移映射覆盖全部旧数据 CSV 与 2 个空包目录之外的 9 个归档包文件
    mp = pd.read_csv(PROCESSED / "catalog/migration_map_v1.csv")
    assert len(mp) == 61
    assert mp["verified"].astype(str).str.lower().eq("true").all()


@pytest.mark.skipif(not (PROCESSED / "catalog/catalog_v1.json").is_file(), reason="真实重构产物尚未生成")
def test_core_discovery_uses_locator():
    from inv_trend.adapters.multi_asset.data.core_dataset import _discover_cleaned_sources

    records = _discover_cleaned_sources(PROCESSED)
    assert len(records) == 24
    assert all("lake" in str(r.path) for r in records)
    by_symbol = {r.symbol: r for r in records}
    assert by_symbol["XAUUSDc"].timeframe == "H4"
    assert by_symbol["AAPL"].dataset == "data_external_equities"


def test_core_discovery_legacy_fallback(tmp_path: Path):
    from inv_trend.adapters.multi_asset.data.core_dataset import _discover_cleaned_sources

    root = tmp_path / "processed_data"
    _write_frame(root / "cleaned/data_old/demo_d1_cleaned.csv", "DEMO", ["2020-01-02 00:00:00+00:00"], 5.0)
    records = _discover_cleaned_sources(root)
    assert len(records) == 1
    assert records[0].dataset == "data_old" and records[0].symbol == "DEMO"
    assert "cleaned" in str(records[0].path)
