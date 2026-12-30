"""processed_data 目录数据结构重构 v1：唯一数据集仓库 + 研究包清单 + 统一索引（可回退）。

新布局（位于 processed_data/ 下，与旧布局并存）：
- lake/<source>/<symbol>/<timeframe>.csv   按 权威来源/品种/周期 组织的唯一数据集（硬链接自旧 cleaned 权威文件，零额外占用）
- packages/<dataset>.json                  研究包/窗口定义：只存清单与引用配方，不存数据副本
- catalog/catalog_v1.json                  数据集/研究包统一索引与统计
- catalog/migration_map_v1.csv             旧路径 → 新数据集/研究包 的逐文件映射（含 MD5/行数校验结果）
- catalog/migration_verify_v1.json         迁移校验汇总与归档收尾核查结论
- catalog/restructure_ledger_v1.json       本次新建硬链接台账（回滚用）

旧布局（cleaned/ merged/ backtest_ready/ metadata/ logs/ raw_index/ us_trend_alerts/ _archive_*）保留为兼容视图，
业务文件不删除、不移动；旧读取路径继续可读，新代码可通过 inv_trend.data.资产定位_v1.ProcessedDataLocator 统一访问。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

REPO = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO / "config" / "数据去重与重叠治理_v1.yaml"
NEW_DIRS = ("lake", "packages", "catalog")
EXCLUDED_FIRST = {"lake", "packages", "catalog", "logs", "metadata", "raw_index", "us_trend_alerts"}
STAGE_TOKENS = ("cleaned", "backtest_ready")
VALUE_COLUMNS = ["open", "high", "low", "close", "volume", "spread"]
NOW = lambda: datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def load_config(path: Path | None = None) -> dict:
    p = Path(path) if path else DEFAULT_CONFIG
    return yaml.safe_load(p.read_text(encoding="utf-8"))


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def canonical_rank(rel: str, cfg: dict) -> tuple:
    prefs = cfg["dedupe"].get("canonical_preference", [])
    pref = len(prefs)
    for i, prefix in enumerate(prefs):
        if rel.startswith(prefix):
            pref = i
            break
    stages = cfg["dedupe"].get("stage_priority", [])
    stage = rel.split("/", 1)[0]
    stage_idx = stages.index(stage) if stage in stages else len(stages)
    return (pref, stage_idx, len(rel), rel)


def _day(value: str | None, end: bool = False):
    if not value:
        return None
    ts = pd.Timestamp(value, tz="UTC")
    if end and len(str(value)) <= 10:
        return ts + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    return ts


def filter_window(df: pd.DataFrame, start: str | None, end: str | None) -> pd.DataFrame:
    lo, hi = _day(start), _day(end, end=True)
    out = df
    if lo is not None:
        out = out[out["date"] >= lo]
    if hi is not None:
        out = out[out["date"] <= hi]
    return out


def frames_equal(a: pd.DataFrame, b: pd.DataFrame, cols: list[str]) -> bool:
    a = a.sort_values(["symbol", "date"]).reset_index(drop=True)
    b = b.sort_values(["symbol", "date"]).reset_index(drop=True)
    if len(a) != len(b):
        return False
    if not (a["symbol"].astype(str).to_numpy() == b["symbol"].astype(str).to_numpy()).all():
        return False
    if not (a["date"].to_numpy() == b["date"].to_numpy()).all():
        return False
    return all(np.array_equal(a[c].to_numpy(), b[c].to_numpy()) for c in cols)


def _dataset_slug(symbol: str) -> str:
    return symbol.strip().lower()


def _dataset_id(source: str, symbol: str, timeframe: str) -> str:
    return f"{source}/{_dataset_slug(symbol)}/{timeframe.lower()}"


# ---------------------------------------------------------------------------
# 旧文件盘点
# ---------------------------------------------------------------------------
def discover_legacy_files(root: Path) -> list[dict]:
    """盘点旧布局下的所有数据 CSV（含 _archive_* 归档文件），只读。"""
    entries = []
    for p in sorted(root.rglob("*.csv")):
        rel = p.relative_to(root).as_posix()
        parts = rel.split("/")
        if parts[0] in EXCLUDED_FIRST:
            continue
        stage_idx = next((i for i, part in enumerate(parts) if part in STAGE_TOKENS), None)
        if stage_idx is None or len(parts) < stage_idx + 3:
            continue
        archive = stage_idx > 0 and parts[0].startswith("_archive_")
        stage = parts[stage_idx]
        dataset = parts[stage_idx + 1]
        df = pd.read_csv(p)
        df["date"] = pd.to_datetime(df["date"], utc=True)
        entries.append({
            "old_path": rel,
            "abs_path": p,
            "archive": archive,
            "archive_dir": parts[0] if archive else None,
            "stage": stage,
            "dataset": dataset,
            "bytes": p.stat().st_size,
            "md5": md5_file(p),
            "sha256": sha256_file(p),
            "rows": int(len(df)),
            "symbols": sorted(df["symbol"].astype(str).unique().tolist()),
            "timeframe": str(df["timeframe"].iloc[0]) if len(df) else None,
            "sources": sorted(df["source"].astype(str).unique().tolist()),
            "start": df["date"].min().isoformat() if len(df) else None,
            "end": df["date"].max().isoformat() if len(df) else None,
            "_df": df,
        })
    return entries


def discover_empty_dataset_dirs(root: Path) -> list[dict]:
    """发现旧布局（含归档）里所有没有数据文件的 dataset 目录。"""
    out = []
    for stage_root in [root / s for s in STAGE_TOKENS] + sorted(root.glob("_archive_*")):
        if not stage_root.is_dir():
            continue
        for stage in STAGE_TOKENS:
            stage_dir = stage_root / stage
            if not stage_dir.is_dir():
                continue
            for d in sorted(stage_dir.iterdir()):
                if d.is_dir() and not any(d.rglob("*.csv")):
                    out.append({"archive": stage_root.name.startswith("_archive_"),
                                "archive_dir": stage_root.name if stage_root.name.startswith("_archive_") else None,
                                "stage": stage, "dataset": d.name,
                                "old_path": d.relative_to(root).as_posix()})
    return out


# ---------------------------------------------------------------------------
# 计划：唯一数据集 + 研究包 + 映射
# ---------------------------------------------------------------------------
def build_plan(root: Path, cfg: dict) -> dict:
    entries = discover_legacy_files(root)
    empty_dirs = discover_empty_dataset_dirs(root)
    by_path = {e["old_path"]: e for e in entries}

    # 1) 唯一数据集：同一 (source, symbol, timeframe) 只保留一个权威文件
    cleaned = [e for e in entries if e["stage"] == "cleaned"]
    groups = defaultdict(list)
    for e in cleaned:
        for sym in e["symbols"]:
            key = (e["sources"][0], sym, e["timeframe"])
            groups[key].append(e)

    datasets = {}
    file_to_dataset = {}
    for key, cands in groups.items():
        source, symbol, tf = key
        # 选择权威文件：非归档优先 → 行数最宽 → 规范前缀优先级
        pick = sorted(cands, key=lambda e: (e["archive"], -e["rows"], canonical_rank(e["old_path"], cfg)))[0]
        ds_id = _dataset_id(source, symbol, tf)
        datasets[ds_id] = {
            "id": ds_id,
            "source": source,
            "symbol": symbol,
            "timeframe": tf,
            "path": f"lake/{source}/{_dataset_slug(symbol)}/{tf.lower()}.csv",
            "legacy_path": pick["old_path"],
            "legacy_dataset": pick["dataset"],
            "rows": pick["rows"],
            "bytes": pick["bytes"],
            "md5": pick["md5"],
            "sha256": pick["sha256"],
            "start": pick["start"],
            "end": pick["end"],
            "columns": list(pick["_df"].columns),
            "derived_from": None,
            "resample": None,
            "legacy_aliases": [],
            "package_refs": [],
        }
        file_to_dataset[pick["old_path"]] = ds_id

    # 派生关系：D1 数据集若存在同源同标的的 H4 数据集，则标记为重采样派生
    rc = cfg["overlap"].get("resample", {})
    for ds_id, ds in datasets.items():
        if ds["timeframe"].upper() != str(rc.get("target_timeframe", "D1")).upper():
            continue
        for other in datasets.values():
            if other["source"] == ds["source"] and other["symbol"] == ds["symbol"] \
                    and other["timeframe"].upper() == str(rc.get("source_timeframe", "H4")).upper():
                ds["derived_from"] = other["id"]
                ds["resample"] = {
                    "day_floor": rc.get("day_floor", "UTC"),
                    "agg": rc.get("agg"),
                    "round_digits": rc.get("round_digits", 6),
                }
                break

    # 2) 旧 cleaned 文件归类：权威源 / 同内容副本 / 窗口视图
    for e in cleaned:
        if e["old_path"] in file_to_dataset:
            e["_relation"] = "lake_source_derived" if datasets[file_to_dataset[e["old_path"]]]["derived_from"] else "lake_source"
            e["_target"] = datasets[file_to_dataset[e["old_path"]]]["path"]
            e["_target_type"] = "dataset"
            continue
        key = (e["sources"][0], e["symbols"][0], e["timeframe"]) if len(e["symbols"]) == 1 else None
        ds_id = _dataset_id(*key) if key else None
        ds = datasets.get(ds_id) if ds_id else None
        if ds and e["md5"] == ds["md5"]:
            e["_relation"] = "identical_copy"
            e["_target"] = ds["path"]
            e["_target_type"] = "dataset"
            ds["legacy_aliases"].append(e["old_path"])
            file_to_dataset[e["old_path"]] = ds_id
        else:
            e["_relation"] = "package_window_view"
            e["_target"] = f"packages/{e['dataset']}.json"
            e["_target_type"] = "package"

    # 3) 研究包清单
    dw = cfg["overlap"]["windows"].get("dataset_windows", {})
    package_names = sorted({e["dataset"] for e in entries} | {d["dataset"] for d in empty_dirs})
    packages = {}
    for name in package_names:
        pkg_files = [e for e in entries if e["dataset"] == name]
        ds_cfg = dw.get(name, {})
        tf = ds_cfg.get("timeframe")
        if not tf:
            for e in pkg_files:
                if e["timeframe"]:
                    tf = e["timeframe"]
                    break
        symbols = list(ds_cfg.get("symbols") or [])
        if not symbols:
            syms = set()
            for e in pkg_files:
                syms.update(e["symbols"])
            symbols = sorted(syms)
        refs = []
        for sym in symbols:
            hit = None
            for ds_id, ds in datasets.items():
                if ds["symbol"].lower() == str(sym).lower() and (tf is None or ds["timeframe"] == tf):
                    hit = ds
                    break
            if hit is None:
                continue
            hit["package_refs"].append(name)
            refs.append({
                "ref": hit["id"],
                "path": hit["path"],
                "symbol": hit["symbol"],
                "source": hit["source"],
                "timeframe": hit["timeframe"],
                "rows": hit["rows"],
                "window": {"start": hit["start"], "end": hit["end"]},
                "derived_from": hit["derived_from"],
            })
        bt_file = next((e for e in pkg_files if e["stage"] == "backtest_ready"), None)
        cleaned_files = [e for e in pkg_files if e["stage"] == "cleaned"]
        status = "empty" if not pkg_files and not refs else ("archived" if pkg_files and all(e["archive"] for e in pkg_files) else "active")
        packages[name] = {
            "schema_version": 1,
            "package": name,
            "status": status,
            "description": _package_description(name, ds_cfg),
            "timeframe": tf,
            "sources": sorted({r["source"] for r in refs}),
            "symbols": [r["symbol"] for r in refs],
            "window": {"start": ds_cfg.get("start"), "end": ds_cfg.get("end")},
            "actual_range": {
                "start": (bt_file["start"] if bt_file else (min((r["window"]["start"] for r in refs), default=None))),
                "end": (bt_file["end"] if bt_file else (max((r["window"]["end"] for r in refs), default=None))),
            },
            "datasets": refs,
            "expected_rows": bt_file["rows"] if bt_file else None,
            "base_package": None,
            "legacy": {
                "cleaned_dir": next((e["old_path"].rsplit("/", 1)[0] for e in cleaned_files), None),
                "cleaned_files": [e["old_path"] for e in cleaned_files],
                "backtest_ready_file": bt_file["old_path"] if bt_file else None,
                "backtest_ready_archived": bt_file["archive"] if bt_file else None,
                "empty_dirs": [d["old_path"] for d in empty_dirs if d["dataset"] == name],
            },
            "stages": {
                "cleaned": {"type": "dataset_refs", "refs": [r["ref"] for r in refs], "stored_copies": 0},
                "merged": {
                    "type": "reference_recipe",
                    "recipe": "concat(cleaned refs) 按 symbol,date 排序，不落盘副本",
                    "stored": False,
                },
                "backtest_ready": {
                    "type": "reference_recipe",
                    "recipe": "同 merged，按 window/symbols 过滤；需落盘时由 locator.read_package 现算",
                    "stored_in_new_layout": False,
                    "legacy_materialized": bt_file["old_path"] if bt_file else None,
                },
            },
            "reuse": {"dataset_ref_count": len(refs), "duplicate_copies_needed": 0},
        }

    # 4) 研究包派生关系：同引用集合的更宽窗口包 / 超集引用包即基座包
    for name, pkg in packages.items():
        refs = {r["ref"] for r in pkg["datasets"]}
        if not refs:
            continue
        best = None
        for other_name, other in packages.items():
            if other_name == name:
                continue
            orefs = {r["ref"] for r in other["datasets"]}
            if not orefs or not refs <= orefs:
                continue
            same_refs = refs == orefs
            # 超集引用，或同引用但窗口更早/更宽
            wider = (other["window"]["start"] is None) or (
                pkg["window"]["start"] is not None and other["window"]["start"] <= pkg["window"]["start"])
            if (orefs > refs) or (same_refs and wider):
                if best is None or len(orefs) > len(best[1]) or (
                        len(orefs) == len(best[1]) and (other["window"]["start"] or "") < (best[2] or "")):
                    best = (other_name, orefs, other["window"]["start"])
        if best:
            pkg["base_package"] = best[0]

    # 5) backtest_ready 旧包文件归类：与某个唯一数据集逐字节相同 → 指向该数据集；否则指向研究包清单
    md5_to_ds = {d["md5"]: d for d in datasets.values()}
    for e in entries:
        if e["stage"] == "backtest_ready":
            hit = md5_to_ds.get(e["md5"])
            if hit is not None:
                e["_relation"] = "identical_copy"
                e["_target"] = hit["path"]
                e["_target_type"] = "dataset"
                if e["old_path"] not in hit["legacy_aliases"]:
                    hit["legacy_aliases"].append(e["old_path"])
                file_to_dataset[e["old_path"]] = hit["id"]
            else:
                e["_relation"] = "package_manifest"
                e["_target"] = f"packages/{e['dataset']}.json"
                e["_target_type"] = "package"

    return {
        "schema_version": 1,
        "generated_at": NOW(),
        "datasets": [datasets[k] for k in sorted(datasets)],
        "packages": [packages[k] for k in sorted(packages)],
        "entries": entries,
        "empty_dirs": empty_dirs,
    }


def _package_description(name: str, ds_cfg: dict) -> str:
    note = ds_cfg.get("note")
    if note:
        return f"{name}：{note}"
    return f"{name}：按 权威数据集 + 窗口/标的参数 重建的研究包（不复制数据）"


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def rebuild_package_frame(root: Path, pkg: dict, start: str | None = None, end: str | None = None,
                          symbols: list[str] | None = None) -> pd.DataFrame:
    """按研究包清单从 lake 数据集现算数据帧（与旧 backtest_ready 文件逐值等价）。"""
    frames = []
    lo = start if start is not None else pkg["window"].get("start")
    hi = end if end is not None else pkg["window"].get("end")
    for ref in pkg["datasets"]:
        if symbols and ref["symbol"] not in symbols:
            continue
        df = pd.read_csv(root / ref["path"])
        df["date"] = pd.to_datetime(df["date"], utc=True)
        df = filter_window(df, lo, hi)
        frames.append(df)
    if not frames:
        return pd.DataFrame(columns=["date", "symbol", "open", "high", "low", "close", "volume", "spread", "source", "timeframe"])
    out = pd.concat(frames, ignore_index=True)
    order = [c for c in ["date", "symbol", "open", "high", "low", "close", "volume", "spread", "source", "timeframe"] if c in out.columns]
    return out[order].sort_values(["symbol", "date"]).reset_index(drop=True)


def verify_plan(root: Path, cfg: dict, plan: dict) -> dict:
    """逐文件校验 旧文件 ↔ 新目标（MD5/行数/逐值），并给出归档收尾核查结论。"""
    datasets_by_path = {d["path"]: d for d in plan["datasets"]}
    packages_by_name = {p["package"]: p for p in plan["packages"]}
    rows_out, mismatches = [], []
    for e in plan["entries"]:
        rec = {
            "old_path": e["old_path"],
            "new_target": e["_target"],
            "target_type": e["_target_type"],
            "relation": e["_relation"],
            "archive": e["archive"],
            "stage": e["stage"],
            "dataset": e["dataset"],
            "rows": e["rows"],
            "md5": e["md5"],
            "sha256": e["sha256"],
            "md5_match": "",
            "rows_match": "",
            "values_equal": "",
            "legacy_readable": (root / e["old_path"]).is_file(),
            "verified": False,
            "note": "",
        }
        if e["_target_type"] == "dataset":
            target = root / e["_target"]
            if not target.is_file():
                rec["note"] = "目标数据集文件不存在"
                mismatches.append(rec)
            else:
                rec["md5_match"] = md5_file(target) == e["md5"]
                rec["rows_match"] = len(pd.read_csv(target)) == e["rows"]
                rec["values_equal"] = rec["md5_match"]
                rec["verified"] = bool(rec["md5_match"] and rec["rows_match"])
                if e["_relation"] == "identical_copy":
                    rec["note"] = "逐字节相同，已与新布局共享同一 inode（或同 MD5）"
            rows_out.append(rec)
            continue
        # 指向研究包的旧文件：窗口 cleaned 或 backtest_ready 包
        pkg = packages_by_name.get(e["dataset"])
        if pkg is None:
            rec["note"] = "研究包清单缺失"
            mismatches.append(rec)
            rows_out.append(rec)
            continue
        target = root / e["_target"]
        if not target.is_file():
            rec["note"] = "研究包清单文件不存在"
            mismatches.append(rec)
            rows_out.append(rec)
            continue
        if e["stage"] == "backtest_ready":
            rebuilt = rebuild_package_frame(root, pkg)
            legacy = e["_df"].sort_values(["symbol", "date"]).reset_index(drop=True)
            eq = frames_equal(rebuilt, legacy, VALUE_COLUMNS)
            rec["rows_match"] = len(rebuilt) == e["rows"]
            rec["values_equal"] = bool(eq)
            rec["verified"] = bool(eq and rec["rows_match"])
            rec["note"] = f"{e['dataset']} 研究包清单：由 {len(pkg['datasets'])} 个 lake 数据集按窗口参数重建，逐值相等={eq}"
        else:
            pkg_frame = rebuild_package_frame(root, pkg, symbols=e["symbols"])
            # 窗口视图只包含该子集标的；按旧 cleaned 文件实际标的过滤比较
            rebuilt = pkg_frame[pkg_frame["symbol"].isin(e["symbols"])].reset_index(drop=True)
            legacy = e["_df"].sort_values(["symbol", "date"]).reset_index(drop=True)
            eq = frames_equal(rebuilt, legacy, VALUE_COLUMNS)
            rec["rows_match"] = len(rebuilt) == e["rows"]
            rec["values_equal"] = bool(eq)
            rec["verified"] = bool(eq and rec["rows_match"])
            rec["note"] = f"{e['dataset']} 研究包窗口视图：由基座包 {pkg['base_package'] or '-'} 对应数据集按窗口参数切片，逐值相等={eq}"
        rows_out.append(rec)
        if not rec["verified"]:
            mismatches.append(rec)

    # 研究包自身校验（非空包均有旧 backtest 文件或窗口文件时逐值核对）
    pkg_checks = []
    for pkg in plan["packages"]:
        name = pkg["package"]
        legacy_rel = pkg["legacy"]["backtest_ready_file"]
        check = {"package": name, "status": pkg["status"], "dataset_refs": len(pkg["datasets"]),
                 "expected_rows": pkg["expected_rows"], "rebuilt_rows": None, "values_equal": None,
                 "base_package": pkg["base_package"]}
        if legacy_rel:
            rebuilt = rebuild_package_frame(root, pkg)
            legacy = pd.read_csv(root / legacy_rel)
            legacy["date"] = pd.to_datetime(legacy["date"], utc=True)
            check["rebuilt_rows"] = int(len(rebuilt))
            check["values_equal"] = bool(frames_equal(rebuilt, legacy, VALUE_COLUMNS))
            check["legacy_file"] = legacy_rel
        elif pkg["status"] == "empty":
            check["values_equal"] = True
            check["legacy_file"] = None
        pkg_checks.append(check)
        if check["values_equal"] is False:
            mismatches.append({"old_path": legacy_rel, "new_target": f"packages/{name}.json",
                               "relation": "package_rebuild_mismatch"})

    # 归档收尾核查
    expected_archives = {
        "_archive_mt5_duplicates/cleaned/data_2020_xau_btc": "duplicate_window",
        "_archive_mt5_duplicates/cleaned/data_2022_xau_btc": "duplicate_window",
        "_archive_mt5_duplicates/cleaned/data_xau_earliest": "duplicate_window",
        "_archive_mt5_duplicates/cleaned/data_2015_xau_btc": "empty_dir",
        "_archive_mt5_duplicates/backtest_ready/data_2020_xau_btc": "duplicate_window",
        "_archive_mt5_duplicates/backtest_ready/data_2022_xau_btc": "duplicate_window",
        "_archive_mt5_duplicates/backtest_ready/data_xau_earliest": "duplicate_window",
        "_archive_mt5_duplicates/backtest_ready/data_2015_xau_btc": "empty_dir",
        "_archive_external_subset/cleaned/data_external_xau_btc": "empty_dir",
        "_archive_external_subset/backtest_ready/data_external_xau_btc": "subset_package",
    }
    archive_rows = []
    active_stale = []
    for rel, kind in expected_archives.items():
        d = root / rel
        files = sorted(p.relative_to(root).as_posix() for p in d.rglob("*.csv")) if d.is_dir() else []
        # 活跃目录中不应再出现同名数据集目录
        stage = "cleaned" if "/cleaned/" in rel else "backtest_ready"
        ds_name = rel.split("/")[-1]
        live_dir = root / stage / ds_name
        if live_dir.exists():
            active_stale.append(live_dir.relative_to(root).as_posix())
        archive_rows.append({
            "archive_path": rel,
            "kind": kind,
            "exists": d.is_dir(),
            "file_count": len(files),
            "files": files,
            "live_dir_removed": not live_dir.exists(),
            "ok": d.is_dir() and not live_dir.exists() and ((kind == "empty_dir" and len(files) == 0) or (kind != "empty_dir" and len(files) > 0)),
        })

    # data_external_xau_btc 是否为 data_external_xau_btc_xag_eth 子集
    ext_subset = {"ok": False, "detail": [], "extra_symbols_in_wide": []}
    bt_subset = root / "_archive_external_subset/backtest_ready/data_external_xau_btc/data_external_xau_btc_external_btcusdt_binance_xauusd_dukas_2005_2026_h4_backtest_ready.csv"
    wide = root / "backtest_ready/data_external_xau_btc_xag_eth/data_external_xau_btc_xag_eth_external_btcusdt_binance_ethusdt_binance_xagusd_dukas_xauusd_dukas_2005_2026_h4_backtest_ready.csv"
    if bt_subset.is_file() and wide.is_file():
        sub_df = pd.read_csv(bt_subset)
        wide_df = pd.read_csv(wide)
        sub_df["date"] = pd.to_datetime(sub_df["date"], utc=True)
        wide_df["date"] = pd.to_datetime(wide_df["date"], utc=True)
        all_ok = True
        for sym, g in sub_df.groupby("symbol", sort=True):
            w = wide_df[wide_df["symbol"] == sym]
            eq = frames_equal(g[["date", "symbol"] + VALUE_COLUMNS], w[["date", "symbol"] + VALUE_COLUMNS], VALUE_COLUMNS) \
                if len(g) == len(w) else False
            all_ok = all_ok and eq
            ext_subset["detail"].append({"symbol": sym, "subset_rows": int(len(g)), "wide_rows": int(len(w)),
                                         "equal_on_all_rows": bool(eq)})
        ext_subset["extra_symbols_in_wide"] = sorted(set(wide_df["symbol"]) - set(sub_df["symbol"]))
        ext_subset["ok"] = bool(all_ok and ext_subset["detail"])

    # MT5 实际起点核查（data_2010_xau_btc 目录名不代表 2010 起）
    starts = []
    for ds in plan["datasets"]:
        if ds["source"] == "mt5" and ds["timeframe"].upper() == "H4":
            starts.append({"dataset": ds["id"], "symbol": ds["symbol"], "start": ds["start"], "end": ds["end"]})
    earliest = min((s["start"] for s in starts), default=None)
    start_check = {
        "ok": bool(earliest and earliest.startswith("2018-02-09")),
        "earliest_start": earliest,
        "rows": starts,
        "note": "data_2010_xau_btc 目录名中的 2010 不是数据起点，MT5 H4 实际起点为 BTCUSDc 2018-02-09 08:00 UTC、XAUUSDc 2018-06-28 00:00 UTC",
    }

    closure = {
        "archive_checks": {"ok": all(r["ok"] for r in archive_rows) and not active_stale, "rows": archive_rows,
                           "active_stale_dirs": active_stale},
        "external_subset_check": ext_subset,
        "mt5_start_check": start_check,
    }
    return {
        "verified_at": NOW(),
        "ok": not mismatches and closure["archive_checks"]["ok"] and ext_subset["ok"] and start_check["ok"],
        "rows": rows_out,
        "packages": pkg_checks,
        "mismatches": mismatches,
        "closure": closure,
    }


# ---------------------------------------------------------------------------
# 构建
# ---------------------------------------------------------------------------
def _link_or_verify(src: Path, dst: Path) -> str:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        if os.path.samefile(src, dst):
            return "already_linked"
        if sha256_file(src) != sha256_file(dst):
            raise RuntimeError(f"目标已存在且内容不同，停止：{dst}")
        return "already_present_same_content"
    os.link(src, dst)
    return "linked"


def _replace_with_hardlink(target: Path, canonical: Path, expected_md5: str) -> str:
    if target.exists() and os.path.samefile(target, canonical):
        return "already_linked"
    if md5_file(target) != expected_md5 or md5_file(canonical) != expected_md5:
        raise RuntimeError(f"归档副本与规范文件 MD5 不一致，跳过：{target}")
    tmp = target.with_name(target.name + ".去重临时链接")
    if tmp.exists():
        tmp.unlink()
    os.link(canonical, tmp)
    os.replace(tmp, target)
    if not os.path.samefile(target, canonical) or md5_file(target) != expected_md5:
        raise RuntimeError(f"硬链接后校验失败：{target}")
    return "linked"


def run_build(root: Path, cfg: dict) -> dict:
    plan = build_plan(root, cfg)
    ledger = {"schema_version": 1, "generated_at": NOW(), "lake_links": [], "archive_links": []}

    # 1) lake 唯一数据集：从旧 cleaned 权威文件硬链接而来（零新增占用）
    for ds in plan["datasets"]:
        src = root / ds["legacy_path"]
        dst = root / ds["path"]
        action = _link_or_verify(src, dst)
        ledger["lake_links"].append({
            "lake_path": ds["path"], "legacy_source": ds["legacy_path"], "dataset": ds["id"],
            "md5": ds["md5"], "sha256": ds["sha256"], "action": action,
        })

    # 2) 归档目录中与 lake 数据集逐字节相同的副本也改为硬链接（不删除、路径不变）
    for e in plan["entries"]:
        if e["_relation"] == "identical_copy" and e["archive"]:
            target = root / e["old_path"]
            canonical = root / e["_target"]
            action = _replace_with_hardlink(target, canonical, e["md5"])
            if action == "linked":
                ledger["archive_links"].append({
                    "path": e["old_path"], "canonical": e["_target"], "md5": e["md5"],
                    "sha256": e["sha256"], "bytes": e["bytes"],
                })

    # 3) 写研究包清单
    (root / "packages").mkdir(parents=True, exist_ok=True)
    for pkg in plan["packages"]:
        write_json(root / "packages" / f"{pkg['package']}.json", pkg)

    # 4) 校验（迁移前后 MD5/行数/逐值）并写索引与映射
    verify = verify_plan(root, cfg, plan)

    # 迁移映射 CSV
    map_df = pd.DataFrame([{k: r.get(k) for k in (
        "old_path", "new_target", "target_type", "relation", "archive", "stage", "dataset",
        "rows", "md5", "md5_match", "rows_match", "values_equal", "legacy_readable", "verified", "note")}
        for r in verify["rows"]])
    (root / "catalog").mkdir(parents=True, exist_ok=True)
    map_df.to_csv(root / "catalog" / "migration_map_v1.csv", index=False, encoding="utf-8")

    # 统计
    legacy_rows = len(verify["rows"])
    archive_rows = sum(1 for r in verify["rows"] if r["archive"])
    native = sum(1 for d in plan["datasets"] if not d["derived_from"])
    derived = len(plan["datasets"]) - native
    ref_total = sum(len(p["datasets"]) for p in plan["packages"])
    non_empty_pkgs = sum(1 for p in plan["packages"] if p["status"] != "empty")
    logical_bytes = sum(d["bytes"] for d in plan["datasets"])
    stats = {
        "legacy_data_files": legacy_rows,
        "legacy_active_files": legacy_rows - archive_rows,
        "legacy_archive_files": archive_rows,
        "unique_datasets": len(plan["datasets"]),
        "native_datasets": native,
        "derived_datasets": derived,
        "packages": len(plan["packages"]),
        "non_empty_packages": non_empty_pkgs,
        "package_dataset_refs": ref_total,
        "unique_dataset_bytes": logical_bytes,
        "file_reduction": legacy_rows - len(plan["datasets"]),
        "file_reduction_ratio": round((legacy_rows - len(plan["datasets"])) / legacy_rows, 4) if legacy_rows else 0.0,
        "reuse_ratio": round(1 - len(plan["datasets"]) / legacy_rows, 4) if legacy_rows else 0.0,
        "avg_refs_per_package": round(ref_total / non_empty_pkgs, 2) if non_empty_pkgs else 0.0,
    }

    catalog = {
        "schema_version": 1,
        "generated_at": NOW(),
        "root": "processed_data",
        "layout": {
            "lake": "唯一数据集仓库：lake/<source>/<symbol>/<timeframe>.csv（按权威来源/品种/周期组织）",
            "packages": "研究包/窗口清单：packages/<dataset>.json（只存引用与参数，不存数据副本）",
            "catalog": "统一索引与迁移校验：catalog/catalog_v1.json、catalog/migration_map_v1.csv",
            "legacy": "旧布局 cleaned/ merged/ backtest_ready/ metadata/ logs/ raw_index/ us_trend_alerts/ _archive_* 作为兼容视图保留",
        },
        "stats": stats,
        "datasets": plan["datasets"],
        "packages": [{
            "package": p["package"],
            "path": f"packages/{p['package']}.json",
            "status": p["status"],
            "timeframe": p["timeframe"],
            "sources": p["sources"],
            "symbols": p["symbols"],
            "window": p["window"],
            "actual_range": p["actual_range"],
            "dataset_refs": [r["ref"] for r in p["datasets"]],
            "dataset_ref_count": len(p["datasets"]),
            "expected_rows": p["expected_rows"],
            "base_package": p["base_package"],
            "legacy_backtest_ready": p["legacy"]["backtest_ready_file"],
        } for p in plan["packages"]],
        "legacy_compat": {
            "preserved_dirs": ["cleaned", "merged", "backtest_ready", "metadata", "logs", "raw_index",
                               "us_trend_alerts", "_archive_mt5_duplicates", "_archive_external_subset"],
            "migration_map": "catalog/migration_map_v1.csv",
            "migration_verify": "catalog/migration_verify_v1.json",
            "restructure_ledger": "catalog/restructure_ledger_v1.json",
            "locator": "inv_trend.data.资产定位_v1.ProcessedDataLocator",
        },
    }
    write_json(root / "catalog" / "catalog_v1.json", catalog)
    write_json(root / "catalog" / "migration_verify_v1.json", verify)
    write_json(root / "catalog" / "restructure_ledger_v1.json", ledger)

    return {
        "built_at": NOW(),
        "stats": stats,
        "verify_ok": verify["ok"],
        "mismatch_count": len(verify["mismatches"]),
        "closure": verify["closure"],
        "ledger": {"lake_links": len(ledger["lake_links"]), "archive_links": len(ledger["archive_links"])},
    }


def run_verify(root: Path) -> dict:
    """对已构建的新布局重新做全量校验（不改任何文件）。"""
    catalog_path = root / "catalog" / "catalog_v1.json"
    if not catalog_path.is_file():
        raise FileNotFoundError("尚未构建新布局：缺少 catalog/catalog_v1.json")
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    cfg = load_config()
    # 重新按当前状态生成计划用于校验（不改文件）
    plan = build_plan(root, cfg)
    verify = verify_plan(root, cfg, plan)
    # 额外核对 catalog 中每个数据集文件与登记 md5 一致、且与旧权威文件硬链接
    catalog_issues = []
    for ds in catalog["datasets"]:
        lake = root / ds["path"]
        legacy = root / ds["legacy_path"]
        if not lake.is_file():
            catalog_issues.append({"dataset": ds["id"], "issue": "lake 文件缺失"})
            continue
        if md5_file(lake) != ds["md5"]:
            catalog_issues.append({"dataset": ds["id"], "issue": "lake 文件 MD5 与索引不一致"})
        if not legacy.is_file() or not os.path.samefile(lake, legacy):
            catalog_issues.append({"dataset": ds["id"], "issue": "lake 与旧权威文件未共享 inode"})
    return {
        "verified_at": NOW(),
        "ok": verify["ok"] and not catalog_issues,
        "verify": verify,
        "catalog_issues": catalog_issues,
        "stats": catalog["stats"],
    }


def run_rollback(root: Path, apply: bool = False, restore_links: bool = True) -> dict:
    """回滚重构：还原归档硬链接为独立副本，并移除本次新建的 lake/packages/catalog。"""
    ledger_path = root / "catalog" / "restructure_ledger_v1.json"
    if not ledger_path.is_file():
        raise FileNotFoundError("未找到重构台账 catalog/restructure_ledger_v1.json，无法回滚")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    actions = []
    # 1) 还原归档副本为独立文件（原路径、原内容）
    if restore_links:
        for item in ledger.get("archive_links", []):
            target = root / item["path"]
            canonical = root / item["canonical"]
            if target.is_file() and canonical.is_file() and os.path.samefile(target, canonical):
                actions.append({"action": "restore_independent_copy", "path": item["path"], "from": item["canonical"]})
                if apply:
                    tmp = target.with_name(target.name + ".回滚临时副本")
                    shutil.copy2(canonical, tmp)
                    os.replace(tmp, target)
                    if os.path.samefile(target, canonical) or md5_file(target) != item["md5"]:
                        raise RuntimeError(f"还原归档副本失败：{item['path']}")
    # 2) 列出并删除新建目录文件（仅 lake/packages/catalog 内由本次生成的清单与硬链接；原文件仍在旧布局）
    for item in ledger.get("lake_links", []):
        lp = root / item["lake_path"]
        if lp.exists():
            actions.append({"action": "remove_lake_link", "path": item["lake_path"],
                            "keeps_original": item["legacy_source"]})
    new_files = []
    for d in NEW_DIRS:
        base = root / d
        if base.is_dir():
            new_files.extend(p.relative_to(root).as_posix() for p in sorted(base.rglob("*")) if p.is_file())
    result = {"rollback_planned_at": NOW(), "apply": apply, "restore_links": restore_links,
              "actions": actions, "new_layout_files": new_files}
    if apply:
        for item in ledger.get("lake_links", []):
            lp = root / item["lake_path"]
            if lp.exists():
                lp.unlink()
        for d in NEW_DIRS:
            base = root / d
            if base.is_dir():
                shutil.rmtree(base)
        result["rolled_back"] = True
    else:
        result["rolled_back"] = False
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="processed_data 目录数据结构重构（可回退）")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--root", type=Path, default=REPO / "processed_data")
    sub = parser.add_subparsers(dest="command", required=True)
    p_plan = sub.add_parser("plan", help="只读生成重构计划（唯一数据集/研究包/映射）")
    p_plan.add_argument("--out", type=Path, required=True)
    p_build = sub.add_parser("build", help="构建新布局（lake/packages/catalog），不删除旧文件")
    p_build.add_argument("--out", type=Path)
    p_verify = sub.add_parser("verify", help="校验新布局与旧文件一致性")
    p_verify.add_argument("--out", type=Path)
    p_roll = sub.add_parser("rollback", help="回滚重构（默认只预览，--apply 执行）")
    p_roll.add_argument("--apply", action="store_true")
    p_roll.add_argument("--keep-links", action="store_true", help="回滚时保留归档硬链接，不还原独立副本")
    p_roll.add_argument("--out", type=Path)
    p_status = sub.add_parser("status", help="查看新布局统计")
    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    root = args.root.resolve()
    try:
        if args.command == "plan":
            plan = build_plan(root, cfg)
            out = {
                "generated_at": NOW(),
                "datasets": plan["datasets"],
                "packages": [{k: v for k, v in p.items()} for p in plan["packages"]],
                "mapping_preview": [{
                    "old_path": e["old_path"], "new_target": e["_target"], "target_type": e["_target_type"],
                    "relation": e["_relation"], "archive": e["archive"], "md5": e["md5"], "rows": e["rows"],
                } for e in plan["entries"]],
                "stats": {
                    "legacy_files": len(plan["entries"]),
                    "unique_datasets": len(plan["datasets"]),
                    "packages": len(plan["packages"]),
                },
            }
            write_json(args.out, out)
            print(json.dumps({"command": "plan", "out": str(args.out), **out["stats"]}, ensure_ascii=False, indent=2))
        elif args.command == "build":
            result = run_build(root, cfg)
            if args.out:
                write_json(args.out, result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == "verify":
            result = run_verify(root)
            if args.out:
                write_json(args.out, result)
            print(json.dumps({k: v for k, v in result.items() if k != "verify"}, ensure_ascii=False, indent=2))
        elif args.command == "rollback":
            result = run_rollback(root, apply=args.apply, restore_links=not args.keep_links)
            if args.out:
                write_json(args.out, result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == "status":
            cat = json.loads((root / "catalog" / "catalog_v1.json").read_text(encoding="utf-8"))
            print(json.dumps({"stats": cat["stats"], "datasets": len(cat["datasets"]),
                              "packages": len(cat["packages"])}, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(json.dumps({"status": "FAIL", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
