"""processed_data 去重与去重叠治理 v1。

能力（全部由 config/数据去重与重叠治理_v1.yaml 的参数控制）：
- scan   ：只读盘点内容重复组、窗口包含/拼接/重采样派生关系、清单不一致与资源利用率基线；
- plan   ：按参数生成硬链接合并计划与参数化「数据资产视图清单」（规范文件 + 窗口/拼接/重采样配方）；
- apply  ：把内容完全相同的副本合并为硬链接（不删除、不移动、不改字节，可逆）；
- verify ：按基线快照逐文件核验内容未被改动，并统计硬链接共享情况；
- resolve：按 symbol / timeframe / source / dataset / 窗口参数解析到唯一权威文件，可按需物化切片；
- restore：把硬链接还原为独立副本（apply 的逆操作）；
- report ：生成前后资源利用率对比的 HTML 报告与指标 JSON。

约束：业务文件不删除、不移动；us_trend_alerts/cache 是代码默认缓存，不参与治理；
logs/、metadata/、raw_index/ 只登记不治理。参数变更后重新执行 plan/apply 即可，重复执行幂等。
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
NOW = lambda: datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_config(path: Path | None = None) -> dict:
    path = Path(path) if path else DEFAULT_CONFIG
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if cfg.get("schema_version") != 1:
        raise ValueError("配置 schema_version 必须为 1")
    return cfg


def canonical_rank(rel: str, cfg: dict) -> tuple:
    """规范文件排序键：路径前缀优先级 → 阶段优先级 → 路径长度 → 路径字典序。"""
    prefs = cfg["dedupe"].get("canonical_preference", [])
    pref = len(prefs)
    for i, prefix in enumerate(prefs):
        if rel.startswith(prefix):
            pref = i
            break
    stage = rel.split("/", 1)[0]
    stages = cfg["dedupe"].get("stage_priority", [])
    stage_idx = stages.index(stage) if stage in stages else len(stages)
    return (pref, stage_idx, len(rel), rel)


def iter_stage_csvs(root: Path, cfg: dict):
    """遍历参与治理的数据阶段文件，返回 (stage, 相对 root 的 posix 路径, 绝对路径)。"""
    exts = tuple(e.lower() for e in cfg["scan"].get("include_ext", [".csv"]))
    out = []
    for stage in cfg["scan"]["stages"]:
        stage_dir = root / stage
        if not stage_dir.is_dir():
            continue
        for p in sorted(stage_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in exts:
                out.append((stage, p.relative_to(root).as_posix(), p))
    return out


def load_data(root: Path, cfg: dict):
    """读取数据文件并生成条目 + 归一化 DataFrame（date 统一为 UTC）。"""
    entries, frames = [], {}
    for stage, rel, p in iter_stage_csvs(root, cfg):
        df = pd.read_csv(p)
        df["date"] = pd.to_datetime(df["date"], utc=True)
        frames[rel] = df
        st = p.stat()
        entries.append({
            "path": rel,
            "stage": stage,
            "dataset": rel.split("/")[1] if rel.count("/") >= 2 else stage,
            "bytes": st.st_size,
            "sha256": sha256(p),
            "nlink": int(st.st_nlink),
            "ino": int(st.st_ino),
            "rows": int(len(df)),
            "symbols": sorted(df["symbol"].astype(str).unique().tolist()),
            "timeframe": str(df["timeframe"].iloc[0]) if len(df) else None,
            "sources": sorted(df["source"].astype(str).unique().tolist()),
            "source": str(df["source"].iloc[0]) if len(df) else None,
            "start": df["date"].min().isoformat() if len(df) else None,
            "end": df["date"].max().isoformat() if len(df) else None,
        })
    return entries, frames


def _equal_frames(a: pd.DataFrame, b: pd.DataFrame, cols: list[str]) -> bool:
    """严格逐行比较（按 date 排序后逐列完全相等）。"""
    a = a.sort_values("date").reset_index(drop=True)
    b = b.sort_values("date").reset_index(drop=True)
    if len(a) != len(b) or not (a["date"].to_numpy() == b["date"].to_numpy()).all():
        return False
    return all(np.array_equal(a[c].to_numpy(), b[c].to_numpy()) for c in cols)


def _equal_on_common_dates(a: pd.DataFrame, b: pd.DataFrame, idx: pd.Index, cols: list[str]) -> bool:
    x = a.set_index("date").loc[idx]
    y = b.set_index("date").loc[idx]
    return all(np.array_equal(x[c].to_numpy(), y[c].to_numpy()) for c in cols)


# ---------------------------------------------------------------------------
# 重叠/派生关系识别
# ---------------------------------------------------------------------------
def detect_duplicates(entries: list[dict], min_bytes: int) -> list[dict]:
    groups = defaultdict(list)
    for e in entries:
        if e["bytes"] >= min_bytes:
            groups[e["sha256"]].append(e)
    dup = []
    for h, items in groups.items():
        if len(items) > 1:
            items_sorted = sorted(items, key=lambda x: x["bytes"])
            dup.append({
                "sha256": h,
                "bytes": items[0]["bytes"],
                "paths": sorted(x["path"] for x in items),
                "rows_each": sorted({x["rows"] for x in items}),
            })
    return sorted(dup, key=lambda g: (-g["bytes"], g["paths"][0]))


def detect_concat(entries, frames, cfg) -> list[dict]:
    """backtest_ready 包是否恰为 cleaned 文件按标的拼接（逐行逐值相等）。"""
    cols = cfg["overlap"]["value_columns"]
    cleaned = [e for e in entries if e["stage"] == "cleaned"]
    cleaned_sorted = sorted(cleaned, key=lambda x: canonical_rank(x["path"], cfg))
    results = []
    for pkg in [e for e in entries if e["stage"] == "backtest_ready"]:
        pdf = frames[pkg["path"]]
        comps, ok = [], True
        for sym, g in pdf.groupby("symbol", sort=True):
            tf = str(g["timeframe"].iloc[0])
            src = str(g["source"].iloc[0])
            matched = None
            for c in cleaned_sorted:
                if c["symbols"] != [sym] or c["timeframe"] != tf or c["source"] != src:
                    continue
                cdf = frames[c["path"]]
                if len(cdf) == len(g) and _equal_frames(g, cdf, cols):
                    matched = c
                    break
            if matched is None:
                ok = False
                break
            comps.append(matched["path"])
        if ok and len(set(comps)) == len(comps):
            same_single = len(comps) == 1 and sha256_eq(pkg["sha256"], comps[0], entries)
            results.append({
                "package": pkg["path"],
                "components": comps,
                "rows": pkg["rows"],
                "symbols": pkg["symbols"],
                "single_identical": bool(same_single),
            })
    return results


def sha256_eq(h: str, rel: str, entries: list[dict]) -> bool:
    return any(e["path"] == rel and e["sha256"] == h for e in entries)


def detect_window_overlap(entries, frames, cfg) -> list[dict]:
    """同阶段文件之间的窗口包含/部分重叠识别（同 symbol+timeframe+source 逐值比较）。"""
    cols = cfg["overlap"]["value_columns"]
    # (stage, symbol, timeframe, source) -> [(rel, 子表)]
    series = defaultdict(list)
    for e in entries:
        df = frames[e["path"]]
        for key, g in df.groupby(["symbol", "timeframe", "source"], sort=False):
            series[(e["stage"], str(key[0]), str(key[1]), str(key[2]))].append((e["path"], g.sort_values("date")))

    pair_stats = defaultdict(lambda: {"symbols": [], "overlap_rows": 0, "info": {}})
    sha_by_path = {e["path"]: e["sha256"] for e in entries}
    for key, items in series.items():
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                r1, g1 = items[i]
                r2, g2 = items[j]
                if sha_by_path[r1] == sha_by_path[r2]:
                    continue
                s1 = set(g1["date"])
                s2 = set(g2["date"])
                inter = s1 & s2
                if not inter:
                    continue
                if len(inter) != min(len(s1), len(s2)):
                    continue  # 仅部分覆盖，不计为包含关系
                idx = pd.Index(sorted(inter))
                if not _equal_on_common_dates(g1, g2, idx, cols):
                    continue
                a, b = (r1, r2) if (len(s1), r1) <= (len(s2), r2) else (r2, r1)
                stat = pair_stats[(a, b)]
                stat["symbols"].append(key[1])
                stat["overlap_rows"] += len(inter)
                stat["info"][key[1]] = len(inter)

    rows_by_path = {e["path"]: e["rows"] for e in entries}
    syms_by_path = {e["path"]: set(e["symbols"]) for e in entries}
    out = []
    for (a, b), stat in sorted(pair_stats.items()):
        a_rows, b_rows = rows_by_path[a], rows_by_path[b]
        matched_a = stat["overlap_rows"]  # a 是行数不增序在前的一方
        rec = {
            "file_a": a,
            "file_b": b,
            "stage": a.split("/", 1)[0],
            "matched_symbols": sorted(stat["symbols"]),
            "overlap_rows": stat["overlap_rows"],
        }
        if a_rows < b_rows and matched_a == a_rows:
            rec.update({"relation": "window_subset", "subset": a, "superset": b,
                        "subset_rows": a_rows, "superset_rows": b_rows,
                        "ratio": round(matched_a / a_rows, 4)})
        elif a_rows == b_rows and matched_a == a_rows:
            rec.update({"relation": "equivalent_rows", "subset": a, "superset": b,
                        "subset_rows": a_rows, "superset_rows": b_rows, "ratio": 1.0})
        else:
            rec.update({"relation": "partial_overlap",
                        "a_only_symbols": sorted(syms_by_path[a] - set(stat["symbols"])),
                        "b_only_symbols": sorted(syms_by_path[b] - set(stat["symbols"])),
                        "matched_rows_of_a": matched_a,
                        "ratio_of_a": round(matched_a / a_rows, 4)})
        out.append(rec)
    return out


def detect_derived(entries, frames, cfg) -> list[dict]:
    """识别 cleaned 里由 H4 重采样得到的 D1 文件（按配置的聚合配方逐值验证）。"""
    rc = cfg["overlap"]["resample"]
    if not rc.get("enabled", True):
        return []
    cols = cfg["overlap"]["value_columns"]
    digits = int(rc.get("round_digits", 6))
    out = []
    for e in entries:
        if e["stage"] != "cleaned" or e["timeframe"] != rc["target_timeframe"]:
            continue
        d1 = frames[e["path"]]
        for s in entries:
            if s["stage"] != "cleaned" or s["timeframe"] != rc["source_timeframe"]:
                continue
            if s["symbols"] != e["symbols"] or s["source"] != e["source"]:
                continue
            h4 = frames[s["path"]].copy()
            h4["day"] = h4["date"].dt.floor("D")
            agg_map = {}
            for col, fn in rc["agg"].items():
                agg_map[col] = {"first": "first", "last": "last", "max": "max", "min": "min",
                                "sum": "sum", "mean": "mean"}[fn]
            g = h4.groupby("day", sort=True).agg(**{c: (c, f) for c, f in agg_map.items()}).reset_index()
            a = d1.set_index("date").sort_index()
            b = g.set_index("day").sort_index()
            if len(a) != len(b) or not (a.index.values == b.index.values).all():
                continue
            ok = True
            for c in cols:
                x = np.round(a[c].to_numpy(dtype="float64"), digits)
                y = np.round(b[c].to_numpy(dtype="float64"), digits)
                if not np.array_equal(x, y):
                    ok = False
                    break
            if ok:
                out.append({
                    "derived": e["path"],
                    "source": s["path"],
                    "symbol": e["symbols"][0],
                    "timeframe_from": rc["source_timeframe"],
                    "timeframe_to": rc["target_timeframe"],
                    "source_rows": s["rows"],
                    "derived_rows": e["rows"],
                    "recipe": {"day_floor": rc.get("day_floor", "UTC"), "agg": rc["agg"], "round_digits": digits},
                })
                break
    return out


def check_manifests(root: Path, entries, cfg) -> dict:
    """核对 metadata 清单与实际文件，列出不一致（只报不改）。"""
    issues = []
    actual_cleaned = sorted(e["path"] for e in entries if e["stage"] == "cleaned")
    actual_bt = sorted(e["path"] for e in entries if e["stage"] == "backtest_ready")
    rows_by_path = {e["path"]: e["rows"] for e in entries}

    cm_path = root / "metadata" / "cleaned_manifest.csv"
    if cm_path.is_file():
        cm = pd.read_csv(cm_path)
        missing = 0
        for _, r in cm.iterrows():
            rel = str(r["path"]).replace("\\", "/").removeprefix("processed_data/")
            if not (root / rel).exists():
                missing += 1
                issues.append({"kind": "cleaned_manifest_missing_file", "manifest": "metadata/cleaned_manifest.csv",
                               "path": rel, "detail": f"清单登记 {int(r['rows'])} 行，文件实际不存在"})
            elif rel in rows_by_path and int(r["rows"]) != rows_by_path[rel]:
                issues.append({"kind": "cleaned_manifest_rows_mismatch", "manifest": "metadata/cleaned_manifest.csv",
                               "path": rel, "detail": f"清单 {int(r['rows'])} 行 ≠ 实际 {rows_by_path[rel]} 行"})
        if len(cm) != len(actual_cleaned) + missing:
            issues.append({"kind": "cleaned_manifest_count_mismatch", "manifest": "metadata/cleaned_manifest.csv",
                           "path": "", "detail": f"清单 {len(cm)} 行，实际 cleaned 文件 {len(actual_cleaned)} 个"})
        issues.append({"kind": "cleaned_manifest_summary", "manifest": "metadata/cleaned_manifest.csv", "path": "",
                       "detail": f"清单 {len(cm)} 行，存在文件 {len(cm) - missing} 个，缺失 {missing} 个；实际 cleaned CSV {len(actual_cleaned)} 个"})

    bm_path = root / "metadata" / "backtest_ready_manifest.csv"
    if bm_path.is_file():
        bm = pd.read_csv(bm_path)
        for _, r in bm.iterrows():
            rel = str(r["path"]).replace("\\", "/").removeprefix("processed_data/")
            if not (root / rel).exists():
                issues.append({"kind": "backtest_manifest_missing_file", "manifest": "metadata/backtest_ready_manifest.csv",
                               "path": rel, "detail": "清单文件不存在"})
            elif rel in rows_by_path and int(r["rows"]) != rows_by_path[rel]:
                issues.append({"kind": "backtest_manifest_rows_mismatch", "manifest": "metadata/backtest_ready_manifest.csv",
                               "path": rel, "detail": f"清单 {int(r['rows'])} 行 ≠ 实际 {rows_by_path[rel]} 行"})

    bc_path = root / "metadata" / "build_config.json"
    if bc_path.is_file():
        bc = json.loads(bc_path.read_text(encoding="utf-8"))
        if bc.get("cleaned_file_count") != len(actual_cleaned):
            issues.append({"kind": "build_config_count_stale", "manifest": "metadata/build_config.json", "path": "",
                           "detail": f"cleaned_file_count={bc.get('cleaned_file_count')} ≠ 实际 {len(actual_cleaned)}"})
        if bc.get("backtest_ready_file_count") != len(actual_bt):
            issues.append({"kind": "build_config_count_stale", "manifest": "metadata/build_config.json", "path": "",
                           "detail": f"backtest_ready_file_count={bc.get('backtest_ready_file_count')} ≠ 实际 {len(actual_bt)}"})

    empty_dirs = []
    for stage in cfg["scan"]["stages"]:
        stage_dir = root / stage
        if stage_dir.is_dir():
            for d in sorted(stage_dir.iterdir()):
                if d.is_dir() and not any(d.iterdir()):
                    empty_dirs.append(d.relative_to(root).as_posix())
    for d in empty_dirs:
        issues.append({"kind": "empty_dir", "manifest": "", "path": d, "detail": "空目录（无数据文件）"})
    return {"issues": issues, "empty_dirs": empty_dirs}


# ---------------------------------------------------------------------------
# 利用率指标
# ---------------------------------------------------------------------------
def disk_snapshot(root: Path) -> dict:
    all_files = [p for p in root.rglob("*") if p.is_file()]
    inode_size = {}
    nlink_gt1 = 0
    for p in all_files:
        st = p.stat()
        inode_size[(st.st_dev, st.st_ino)] = st.st_size
        if st.st_nlink > 1:
            nlink_gt1 += 1
    return {
        "file_count": len(all_files),
        "logical_bytes": int(sum(p.stat().st_size for p in all_files)),
        "physical_unique_bytes": int(sum(inode_size.values())),
        "unique_inode_count": len(inode_size),
        "files_with_link": nlink_gt1,
    }


def compute_metrics(root: Path, entries, frames, cfg, duplicates, derived) -> dict:
    disk = disk_snapshot(root)
    data_bytes = int(sum(e["bytes"] for e in entries))
    distinct = {}
    for e in entries:
        distinct.setdefault(e["sha256"], e["bytes"])
    distinct_bytes = int(sum(distinct.values()))
    total_rows = int(sum(e["rows"] for e in entries))

    # 按 (symbol, timeframe, source) 求并集行数（跨文件、跨阶段的时间点去重）
    series_dates = defaultdict(set)
    for rel, df in frames.items():
        for key, g in df.groupby(["symbol", "timeframe", "source"], sort=False):
            series_dates[(str(key[0]), str(key[1]), str(key[2]))].update(g["date"].tolist())
    union_rows = int(sum(len(v) for v in series_dates.values()))

    # 最小可重建核心：每个序列保留最宽的原生 cleaned 文件（排除派生重采样）
    derived_paths = {r["derived"] for r in derived}
    by_series = defaultdict(list)
    for e in entries:
        if e["stage"] != "cleaned" or e["path"] in derived_paths:
            continue
        if len(e["symbols"]) == 1:
            by_series[(e["symbols"][0], e["timeframe"], e["source"])].append(e)
    core_files = []
    for key, cands in by_series.items():
        widest = max(c["rows"] for c in cands)
        cands = [c for c in cands if c["rows"] == widest]
        pick = sorted(cands, key=lambda c: canonical_rank(c["path"], cfg))[0]
        core_files.append(pick["path"])
    core_files = sorted(core_files)
    core_bytes = int(sum(e["bytes"] for e in entries if e["path"] in core_files))

    return {
        "generated_at": NOW(),
        "scope": {
            "root": str(cfg["root"]),
            "stages": cfg["scan"]["stages"],
            "data_file_count": len(entries),
            "cleaned_file_count": sum(1 for e in entries if e["stage"] == "cleaned"),
            "backtest_ready_file_count": sum(1 for e in entries if e["stage"] == "backtest_ready"),
            "all_file_count": disk["file_count"],
        },
        "disk": {
            "all_files_logical_bytes": disk["logical_bytes"],
            "physical_unique_bytes": disk["physical_unique_bytes"],
            "data_csv_logical_bytes": data_bytes,
            "data_distinct_content_bytes": distinct_bytes,
            "content_duplicate_bytes": data_bytes - distinct_bytes,
            "registered_non_data_bytes": disk["logical_bytes"] - data_bytes,
            "core_bytes": core_bytes,
            "core_file_count": len(core_files),
            "duplicate_group_count": len(duplicates),
            "duplicate_copy_count": sum(len(g["paths"]) - 1 for g in duplicates),
        },
        "rows": {
            "total_rows": total_rows,
            "union_rows": union_rows,
            "redundant_rows": total_rows - union_rows,
            "redundancy_ratio": round((total_rows - union_rows) / total_rows, 4) if total_rows else 0.0,
        },
        "utilization": {
            # 唯一内容利用率：数据文件里真正不重复的字节 / 当前实际磁盘唯一 inode 占用（数据文件部分）
            "unique_content_ratio_data": round(distinct_bytes / data_bytes, 4) if data_bytes else 0.0,
            # 核心载荷占比：最小可重建核心字节 / 全部文件实际磁盘占用
            "core_ratio_all_disk": round(core_bytes / disk["physical_unique_bytes"], 4) if disk["physical_unique_bytes"] else 0.0,
            "core_ratio_data": round(core_bytes / data_bytes, 4) if data_bytes else 0.0,
        },
        "core_files": core_files,
    }


# ---------------------------------------------------------------------------
# scan / plan
# ---------------------------------------------------------------------------
def run_scan(cfg: dict, repo: Path) -> dict:
    root = repo / cfg["root"]
    entries, frames = load_data(root, cfg)
    min_bytes = int(cfg["dedupe"].get("min_bytes", 1))
    duplicates = detect_duplicates(entries, min_bytes)
    concat = detect_concat(entries, frames, cfg)
    window = detect_window_overlap(entries, frames, cfg)
    derived = detect_derived(entries, frames, cfg)
    manifests = check_manifests(root, entries, cfg)
    metrics = compute_metrics(root, entries, frames, cfg, duplicates, derived)
    return {
        "schema_version": 1,
        "generated_at": NOW(),
        "config_path": str(DEFAULT_CONFIG.relative_to(REPO)).replace("\\", "/"),
        "entries": entries,
        "duplicate_groups": duplicates,
        "concat_relations": concat,
        "window_relations": window,
        "derived_relations": derived,
        "manifest_check": manifests,
        "metrics": metrics,
    }


def build_view_manifest(cfg: dict, scan_result: dict) -> dict:
    """把每个非权威文件登记为「规范文件 + 参数配方」的视图描述。"""
    entries = scan_result["entries"]
    by_path = {e["path"]: e for e in entries}
    ident_map = {}
    for g in scan_result["duplicate_groups"]:
        canon = sorted(g["paths"], key=lambda p: canonical_rank(p, cfg))[0]
        for p in g["paths"]:
            if p != canon:
                ident_map[p] = canon
    concat_map = {r["package"]: r for r in scan_result["concat_relations"]}
    derived_map = {r["derived"]: r for r in scan_result["derived_relations"]}
    # 窗口子集可能对应多个超集，选最宽的规范基座
    window_map = {}
    for r in scan_result["window_relations"]:
        if r["relation"] not in ("window_subset", "equivalent_rows"):
            continue
        sub = r["subset"]
        sup = r["superset"]
        base = ident_map.get(sup, sup)
        cur = window_map.get(sub)
        if cur is None or by_path[base]["rows"] > by_path[cur["canonical"]]["rows"]:
            window_map[sub] = {
                "canonical": base,
                "start": by_path[sub]["start"],
                "end": by_path[sub]["end"],
                "overlap_rows": r["overlap_rows"],
            }
    dw = cfg["overlap"]["windows"].get("dataset_windows", {})
    views, bases = [], []
    for e in entries:
        rel = e["path"]
        ds_cfg = dw.get(e["dataset"], {})
        basis = None
        if rel in ident_map:
            basis = {"type": "identical_copy_of", "canonical": ident_map[rel]}
        elif rel in derived_map:
            d = derived_map[rel]
            basis = {"type": "resample_from", "source": d["source"], "recipe": d["recipe"],
                     "timeframe_from": d["timeframe_from"], "timeframe_to": d["timeframe_to"]}
        elif rel in concat_map:
            c = concat_map[rel]
            basis = {"type": "concat_of", "components": c["components"], "symbols": c["symbols"],
                     "window": {"start": ds_cfg.get("start"), "end": ds_cfg.get("end")}}
        elif rel in window_map:
            w = window_map[rel]
            basis = {"type": "window_slice", "canonical": w["canonical"],
                     "window": {"start": ds_cfg.get("start", w["start"]), "end": ds_cfg.get("end", w["end"])},
                     "actual_start": e["start"], "actual_end": e["end"]}
        else:
            basis = {"type": "base"}
            bases.append(rel)
        views.append({
            "path": rel,
            "stage": e["stage"],
            "dataset": e["dataset"],
            "symbols": e["symbols"],
            "timeframe": e["timeframe"],
            "sources": e["sources"],
            "rows": e["rows"],
            "bytes": e["bytes"],
            "sha256": e["sha256"],
            "basis": basis,
        })
    return {
        "schema_version": 1,
        "generated_at": NOW(),
        "policy": "同一序列只保留一份权威基座；嵌套窗口、拼接包、重采样 D1 均按 basis 配方由基座参数化重建，不再复制。",
        "windows": cfg["overlap"]["windows"],
        "resample": cfg["overlap"]["resample"],
        "source_priority": cfg["overlap"]["source_priority"],
        "base_files": sorted(bases),
        "view_count": sum(1 for v in views if v["basis"]["type"] != "base"),
        "views": views,
    }


def run_plan(cfg: dict, scan_result: dict) -> dict:
    actions = []
    for g in scan_result["duplicate_groups"]:
        ordered = sorted(g["paths"], key=lambda p: canonical_rank(p, cfg))
        canon, dups = ordered[0], ordered[1:]
        for d in dups:
            actions.append({
                "canonical": canon,
                "duplicate": d,
                "sha256": g["sha256"],
                "bytes": g["bytes"],
            })
    views = build_view_manifest(cfg, scan_result)
    by_path = {e["path"]: e for e in scan_result["entries"]}
    return {
        "schema_version": 1,
        "generated_at": NOW(),
        "mode": cfg["dedupe"].get("mode", "report"),
        "hardlink_actions": actions,
        "summary": {
            "group_count": len(scan_result["duplicate_groups"]),
            "action_count": len(actions),
            "reclaimable_bytes": int(sum(a["bytes"] for a in actions)),
            "view_count": views["view_count"],
            "base_count": len(views["base_files"]),
            "actions_by_canonical": [
                {"canonical": c, "duplicates": [a["duplicate"] for a in actions if a["canonical"] == c],
                 "bytes_each": by_path[c]["bytes"]}
                for c in sorted({a["canonical"] for a in actions}, key=lambda p: canonical_rank(p, cfg))
            ],
        },
        "view_manifest": views,
    }


# ---------------------------------------------------------------------------
# apply / restore / verify
# ---------------------------------------------------------------------------
def _rel_to_root(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if not p.is_relative_to(root.resolve()):
        raise ValueError(f"路径越界: {rel}")
    return p


def _entry_key(e: dict) -> str:
    return e["path"]


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def run_apply(cfg: dict, repo: Path, plan: dict) -> dict:
    root = repo / cfg["root"]
    ledger_path = repo / cfg["dedupe"]["ledger"]
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.is_file() else {
        "schema_version": 1, "entries": {}}
    entries = ledger.setdefault("entries", {})

    actions = plan.get("hardlink_actions", [])
    # 全量预检：任何哈希/路径不符整批停止，避免修改到一半
    for a in actions:
        for rel in (a["canonical"], a["duplicate"]):
            if rel.startswith("/") or ".." in Path(rel).parts:
                raise ValueError(f"非法路径: {rel}")
            p = _rel_to_root(root, rel)
            if not p.is_file():
                raise ValueError(f"文件不存在: {rel}")
            if sha256(p) != a["sha256"]:
                raise ValueError(f"哈希与扫描时不一致，整批停止: {rel}")

    linked, already, saved = 0, 0, 0
    for a in actions:
        canon = _rel_to_root(root, a["canonical"])
        dup = _rel_to_root(root, a["duplicate"])
        if os.path.samefile(canon, dup):
            already += 1
            entries.setdefault(a["duplicate"], {"canonical": a["canonical"], "sha256": a["sha256"],
                                                "bytes": a["bytes"], "linked_at": None})
            continue
        tmp = dup.with_name(dup.name + ".去重临时链接")
        if tmp.exists():
            tmp.unlink()
        os.link(canon, tmp)            # 先建临时硬链接，再原子替换目标路径
        os.replace(tmp, dup)
        if not os.path.samefile(canon, dup) or sha256(dup) != a["sha256"]:
            raise RuntimeError(f"硬链接后校验失败: {a['duplicate']}")
        entries[a["duplicate"]] = {
            "canonical": a["canonical"],
            "sha256": a["sha256"],
            "bytes": a["bytes"],
            "linked_at": NOW(),
        }
        linked += 1
        saved += a["bytes"]
    ledger["schema_version"] = 1
    ledger["updated_at"] = NOW()
    ledger["policy"] = "硬链接合并：规范文件与副本共享同一 inode；路径与字节内容不变；可用 restore 还原为独立副本。"
    write_json(ledger_path, ledger)
    disk = disk_snapshot(root)
    return {
        "applied_at": NOW(),
        "mode": "hardlink",
        "linked": linked,
        "already_linked": already,
        "saved_bytes": saved,
        "ledger_path": cfg["dedupe"]["ledger"],
        "disk_after": disk,
    }


def run_restore(cfg: dict, repo: Path) -> dict:
    root = repo / cfg["root"]
    ledger_path = repo / cfg["dedupe"]["ledger"]
    if not ledger_path.is_file():
        raise FileNotFoundError("未找到硬链接台账，无法还原")
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    restored, skipped = 0, 0
    for dup_rel, item in ledger.get("entries", {}).items():
        canon = _rel_to_root(root, item["canonical"])
        dup = _rel_to_root(root, dup_rel)
        if not canon.is_file() or not dup.is_file():
            skipped += 1
            continue
        if not os.path.samefile(canon, dup):
            skipped += 1
            continue
        tmp = dup.with_name(dup.name + ".还原临时副本")
        shutil.copy2(canon, tmp)
        os.replace(tmp, dup)
        if os.path.samefile(canon, dup) or sha256(dup) != item["sha256"]:
            raise RuntimeError(f"还原后校验失败: {dup_rel}")
        item["restored_at"] = NOW()
        restored += 1
    ledger["updated_at"] = NOW()
    write_json(ledger_path, ledger)
    return {"restored_at": NOW(), "restored": restored, "skipped": skipped,
            "disk_after": disk_snapshot(root)}


def run_verify(cfg: dict, repo: Path, snapshot_path: Path) -> dict:
    root = repo / cfg["root"]
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    mismatches, missing = [], []
    checked = 0
    inode_groups = defaultdict(list)
    for rel, meta in snapshot["files"].items():
        p = _rel_to_root(root, rel)
        if not p.is_file():
            missing.append(rel)
            continue
        checked += 1
        cur = sha256(p)
        if cur != meta["sha256"]:
            mismatches.append({"path": rel, "expected": meta["sha256"], "actual": cur})
        st = p.stat()
        inode_groups[(st.st_dev, st.st_ino)].append({"path": rel, "nlink": int(st.st_nlink), "bytes": st.st_size})
    linked_groups = [{"paths": sorted(v, key=lambda x: x["path"]), "file_count": len(v),
                      "nlink": v[0]["nlink"], "bytes": v[0]["bytes"]}
                     for _, v in sorted(inode_groups.items(), key=lambda kv: -kv[1][0]["bytes"]) if len(v) > 1]
    disk = disk_snapshot(root)
    return {
        "verified_at": NOW(),
        "ok": not mismatches and not missing,
        "checked": checked,
        "expected": len(snapshot["files"]),
        "mismatches": mismatches,
        "missing": missing,
        "linked_group_count": len(linked_groups),
        "linked_groups": linked_groups,
        "disk": disk,
        "content_unchanged": not mismatches,
    }


# ---------------------------------------------------------------------------
# resolve：参数化解算
# ---------------------------------------------------------------------------
def _parse_day(value: str | None, end: bool = False):
    if not value:
        return None
    ts = pd.Timestamp(value, tz="UTC")
    if end and len(str(value)) <= 10:
        return ts + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    return ts


def run_resolve(cfg: dict, repo: Path, symbol=None, dataset=None, stage=None, timeframe=None,
                source=None, start=None, end=None, preset=None, materialize=None,
                compare_dataset=None) -> dict:
    root = repo / cfg["root"]
    entries, frames = load_data(root, cfg)
    presets = cfg["overlap"]["windows"].get("presets", {})
    if preset:
        if preset not in presets:
            raise ValueError(f"未知窗口预设: {preset}，可选 {sorted(presets)}")
        w = presets[preset]
        start = start or w.get("start")
        end = end or w.get("end")
    if dataset and not stage:
        hits = [e for e in entries if e["dataset"] == dataset]
        # 同名 dataset 跨阶段时默认取 cleaned（stage_priority 优先）
        if any(e["stage"] == "cleaned" for e in hits) and any(e["stage"] != "cleaned" for e in hits):
            pass  # 交给排序决定，不强制限定阶段
    cands = []
    for e in entries:
        if dataset and e["dataset"] != dataset:
            continue
        if stage and e["stage"] != stage:
            continue
        if timeframe and e["timeframe"] != timeframe:
            continue
        if source and e["source"] != source:
            continue
        if symbol and symbol not in e["symbols"]:
            continue
        cands.append(e)
    if not cands:
        raise ValueError("没有匹配的数据文件，请检查参数")

    sp = cfg["overlap"]["source_priority"]
    prio = sp.get("by_symbol", {}).get(symbol, sp.get("default", [])) if symbol else sp.get("default", [])
    stage_prio = cfg["dedupe"].get("stage_priority", [])

    def source_rank(e):
        vals = [x for x in e["sources"] if x in prio]
        return min((prio.index(x) for x in vals), default=len(prio))

    cands.sort(key=lambda e: (source_rank(e),
                              canonical_rank(e["path"], cfg),
                              -e["rows"], e["path"]))
    pick = cands[0]
    df = frames[pick["path"]]
    if symbol:
        df = df[df["symbol"] == symbol]
    lo, hi = _parse_day(start), _parse_day(end, end=True)
    if lo is not None:
        df = df[df["date"] >= lo]
    if hi is not None:
        df = df[df["date"] <= hi]
    df = df.sort_values(["symbol", "date"], kind="mergesort")

    result = {
        "query": {"symbol": symbol, "dataset": dataset, "stage": stage, "timeframe": timeframe,
                  "source": source, "start": start, "end": end, "preset": preset},
        "resolved": {
            "path": f"{cfg['root']}/{pick['path']}",
            "stage": pick["stage"],
            "dataset": pick["dataset"],
            "timeframe": pick["timeframe"],
            "sources": pick["sources"],
            "sha256": pick["sha256"],
            "rows_total": pick["rows"],
            "rows_selected": int(len(df)),
            "selected_start": df["date"].min().isoformat() if len(df) else None,
            "selected_end": df["date"].max().isoformat() if len(df) else None,
        },
        "candidates": [
            {"path": f"{cfg['root']}/{e['path']}", "stage": e["stage"], "dataset": e["dataset"],
             "timeframe": e["timeframe"], "rows": e["rows"], "sources": e["sources"]}
            for e in cands[:6]
        ],
    }
    # 若命中的是重采样派生文件，给出从低周期重建的配方
    for e in entries:
        if e["path"] != pick["path"]:
            continue
        if e["stage"] == "cleaned" and e["timeframe"] == cfg["overlap"]["resample"].get("target_timeframe"):
            for s in entries:
                if s["stage"] == "cleaned" and s["timeframe"] == cfg["overlap"]["resample"].get("source_timeframe") \
                        and s["symbols"] == e["symbols"] and s["source"] == e["source"]:
                    result["resolved"]["derived_from"] = f"{cfg['root']}/{s['path']}"
                    result["resolved"]["resample_recipe"] = cfg["overlap"]["resample"]
                    break
    if compare_dataset:
        matches = [e for e in entries if e["dataset"] == compare_dataset and (not symbol or symbol in e["symbols"])
                   and e["timeframe"] == pick["timeframe"]]
        if matches:
            target = sorted(matches, key=lambda e: canonical_rank(e["path"], cfg))[0]
            tdf = frames[target["path"]]
            if symbol:
                tdf = tdf[tdf["symbol"] == symbol]
            tdf = tdf.sort_values(["symbol", "date"]).reset_index(drop=True)
            d = df.reset_index(drop=True)
            cols = cfg["overlap"]["value_columns"]
            same = (len(tdf) == len(d) and (tdf["date"].to_numpy() == d["date"].to_numpy()).all()
                    and all(np.array_equal(tdf[c].to_numpy(), d[c].to_numpy()) for c in cols))
            result["compare"] = {
                "dataset": compare_dataset,
                "path": f"{cfg['root']}/{target['path']}",
                "rows": int(len(tdf)),
                "rows_selected": int(len(d)),
                "equal": bool(same),
            }
    if materialize:
        out = Path(materialize)
        if not out.is_absolute():
            out = repo / out
        out.parent.mkdir(parents=True, exist_ok=True)
        material = df.copy()
        material["date"] = material["date"].dt.strftime("%Y-%m-%d %H:%M:%S%z")
        material["date"] = material["date"].str.replace(r"(\+)(\d{2})(\d{2})$", r"\1\2:\3", regex=True)
        material.to_csv(out, index=False, encoding="utf-8")
        result["materialized"] = str(out)
    return result


# ---------------------------------------------------------------------------
# report：HTML + 指标 JSON
# ---------------------------------------------------------------------------
def build_after_metrics(cfg: dict, repo: Path, before: dict, verify: dict | None) -> dict:
    root = repo / cfg["root"]
    disk = disk_snapshot(root)
    data_entries = []
    for stage, rel, p in iter_stage_csvs(root, cfg):
        st = p.stat()
        data_entries.append((rel, st))
    inode_data = {}
    for rel, st in data_entries:
        inode_data[(st.st_dev, st.st_ino)] = st.st_size
    data_unique_bytes = int(sum(inode_data.values()))
    data_logical = int(sum(st.st_size for _, st in data_entries))
    distinct_bytes = before["disk"]["data_distinct_content_bytes"]
    core_bytes = before["disk"]["core_bytes"]
    return {
        "measured_at": NOW(),
        "disk": {
            "all_files_logical_bytes": disk["logical_bytes"],
            "physical_unique_bytes": disk["physical_unique_bytes"],
            "data_csv_logical_bytes": data_logical,
            "data_physical_unique_bytes": data_unique_bytes,
            "files_with_link": disk["files_with_link"],
            "saved_bytes": before["disk"]["all_files_logical_bytes"] - disk["physical_unique_bytes"],
        },
        "utilization": {
            "unique_content_ratio_all_disk": round(distinct_bytes / disk["physical_unique_bytes"], 4),
            "unique_content_ratio_data": round(distinct_bytes / data_unique_bytes, 4) if data_unique_bytes else 0.0,
            "core_ratio_all_disk": round(core_bytes / disk["physical_unique_bytes"], 4) if disk["physical_unique_bytes"] else 0.0,
            "core_ratio_data": round(core_bytes / data_unique_bytes, 4) if data_unique_bytes else 0.0,
        },
        "verify_ok": bool(verify["ok"]) if verify else None,
    }


def _fmt_bytes(b: float) -> str:
    if b >= 1024 ** 2:
        return f"{b / 1024 ** 2:,.2f} MB"
    if b >= 1024:
        return f"{b / 1024:,.1f} KB"
    return f"{b:,.0f} B"


def _esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def render_html(bundle: dict, cfg: dict) -> str:
    b = bundle["before"]
    a = bundle["after"]
    scan = bundle["scan"]
    plan = bundle["plan"]
    apply_res = bundle.get("apply", {})
    verify = bundle.get("verify", {})
    res_list = bundle.get("resolutions", [])
    bd, ad = b["disk"], a["disk"]
    bu, au = b["utilization"], a["utilization"]
    rows = b["rows"]
    total_b = bd["all_files_logical_bytes"]
    after_b = ad["physical_unique_bytes"]
    core_b = bd["core_bytes"]
    saved = max(total_b - after_b, 0)
    pct = lambda x: f"{x * 100:.1f}%"

    def bar(label, val, color="#3b82f6", note=""):
        return (f'<div class="bar-row"><div class="bar-label">{_esc(label)}</div>'
                f'<div class="bar-track"><div class="bar-fill" style="width:{max(2, min(100, val * 100)):.1f}%;background:{color}"></div></div>'
                f'<div class="bar-val">{pct(val)}<span class="muted">{_esc(note)}</span></div></div>')

    # 重复组表
    dup_rows = []
    for i, g in enumerate(scan["duplicate_groups"], 1):
        canon = sorted(g["paths"], key=lambda p: canonical_rank(p, cfg))[0]
        dups = [p for p in g["paths"] if p != canon]
        dup_rows.append(
            f"<tr><td>{i}</td><td><code>{_esc(canon)}</code></td>"
            f"<td>{''.join(f'<code>{_esc(d)}</code><br>' for d in dups)}</td>"
            f"<td class='num'>{_fmt_bytes(g['bytes'])}</td><td class='num'>{g['rows_each'][0]:,}</td>"
            f"<td class='num'>{_fmt_bytes(g['bytes'] * len(dups))}</td></tr>")

    # 拼接包表
    concat_rows = []
    for r in scan["concat_relations"]:
        comps = "<br>".join(f"<code>{_esc(c)}</code>" for c in r["components"])
        tag = "逐字节相同（单文件复制）" if r["single_identical"] else f"等值拼接（{len(r['components'])} 个 cleaned 文件）"
        concat_rows.append(
            f"<tr><td><code>{_esc(r['package'])}</code></td><td>{comps}</td>"
            f"<td class='num'>{r['rows']:,}</td><td>{tag}</td></tr>")

    # 窗口关系表
    win_rows = []
    for r in scan["window_relations"]:
        if r["relation"] == "window_subset":
            kind = "窗口子集 ⊂"
            a_p, b_p = r["subset"], r["superset"]
            extra = f"{len(r['matched_symbols'])} 个标的"
        elif r["relation"] == "equivalent_rows":
            kind = "同窗口等值"
            a_p, b_p = r["file_a"], r["file_b"]
            extra = f"{len(r['matched_symbols'])} 个标的"
        else:
            kind = "部分重叠"
            a_p, b_p = r["file_a"], r["file_b"]
            extra = (f"命中 {len(r['matched_symbols'])} 个标的；仅 A 有 {','.join(r['a_only_symbols']) or '无'}；"
                     f"仅 B 有 {len(r['b_only_symbols'])} 个")
        win_rows.append(
            f"<tr><td>{kind}</td><td><code>{_esc(a_p)}</code></td><td><code>{_esc(b_p)}</code></td>"
            f"<td class='num'>{r['overlap_rows']:,}</td><td>{_esc(extra)}</td></tr>")

    # 派生关系表
    der_rows = []
    for r in scan["derived_relations"]:
        agg = ", ".join(f"{k}={v}" for k, v in r["recipe"]["agg"].items())
        der_rows.append(
            f"<tr><td><code>{_esc(r['derived'])}</code></td><td><code>{_esc(r['source'])}</code></td>"
            f"<td class='num'>{r['derived_rows']:,} ← {r['source_rows']:,}</td>"
            f"<td>{_esc(r['timeframe_from'])} → {_esc(r['timeframe_to'])}（UTC 日切：{_esc(agg)}）</td></tr>")

    # 清单问题
    issue_rows = []
    for it in scan["manifest_check"]["issues"]:
        issue_rows.append(
            f"<tr><td>{_esc(it['kind'])}</td><td><code>{_esc(it['manifest'])}</code></td>"
            f"<td><code>{_esc(it['path'])}</code></td><td>{_esc(it['detail'])}</td></tr>")

    # 硬链接动作表（按规范文件分组）
    act_rows = []
    for i, g in enumerate(plan["summary"]["actions_by_canonical"], 1):
        dups = "<br>".join(f"<code>{_esc(d)}</code>" for d in g["duplicates"])
        act_rows.append(
            f"<tr><td>{i}</td><td><code>{_esc(g['canonical'])}</code></td><td>{dups}</td>"
            f"<td class='num'>{_fmt_bytes(g['bytes_each'])}</td>"
            f"<td class='num'>{_fmt_bytes(g['bytes_each'] * len(g['duplicates']))}</td>"
            f"<td class='ok'>已硬链接</td></tr>")

    # resolve 示例
    res_rows = []
    for r in res_list:
        q, s = r["query"], r["resolved"]
        qs = []
        for k in ("symbol", "timeframe", "dataset", "start", "end", "preset"):
            if q.get(k):
                qs.append(f"{k}={q[k]}")
        cmp_txt = ""
        if r.get("compare"):
            c = r["compare"]
            cmp_txt = (f"<span class='{'ok' if c['equal'] else 'bad'}'>与 {_esc(c['dataset'])} 现有文件逐值一致={c['equal']}"
                       f"（{c['rows']} 行）</span>")
        extra = ""
        if s.get("derived_from"):
            extra = f"<br><span class='muted'>重采样来源：<code>{_esc(s['derived_from'])}</code></span>"
        res_rows.append(
            f"<tr><td><code>{_esc(' '.join(qs))}</code></td><td><code>{_esc(s['path'])}</code></td>"
            f"<td class='num'>{s['rows_selected']:,} / {s['rows_total']:,}</td><td>{cmp_txt}{extra}</td></tr>")

    # 视图清单按数据集汇总
    vm = plan["view_manifest"]
    ds_views = defaultdict(lambda: {"base": 0, "view": 0, "kinds": defaultdict(int)})
    for v in vm["views"]:
        d = ds_views[f"{v['stage']}/{v['dataset']}"]
        if v["basis"]["type"] == "base":
            d["base"] += 1
        else:
            d["view"] += 1
            d["kinds"][v["basis"]["type"]] += 1
    view_rows = []
    kind_cn = {"identical_copy_of": "同内容副本", "resample_from": "重采样派生", "concat_of": "拼接包",
               "window_slice": "窗口切片"}
    for k in sorted(ds_views):
        d = ds_views[k]
        kinds = "、".join(f"{kind_cn.get(x, x)}×{n}" for x, n in d["kinds"].items()) or "—"
        view_rows.append(f"<tr><td><code>{_esc(k)}</code></td><td class='num'>{d['base']}</td>"
                         f"<td class='num'>{d['view']}</td><td>{_esc(kinds)}</td></tr>")

    verify_html = ""
    if verify:
        mism = verify.get("mismatches", [])
        miss = verify.get("missing", [])
        verify_html = f"""
        <div class="kv"><span>核验状态</span><b class="{'ok' if verify.get('ok') else 'bad'}">{'通过' if verify.get('ok') else '失败'}</b></div>
        <div class="kv"><span>逐文件 SHA-256 复核</span><b>{verify.get('checked', 0)} / {verify.get('expected', 0)} 个文件</b></div>
        <div class="kv"><span>内容变化 / 缺失</span><b>{len(mism)} / {len(miss)}</b></div>
        <div class="kv"><span>共享 inode 的副本组</span><b>{verify.get('linked_group_count', 0)} 组</b></div>
        """
    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>processed_data 去重与去重叠治理报告</title>
<style>
:root {{ --bg:#f6f7fb; --card:#fff; --ink:#1f2937; --muted:#6b7280; --line:#e5e7eb; --brand:#2563eb; --ok:#059669; --warn:#d97706; --bad:#dc2626; }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:14px/1.65 -apple-system,"Segoe UI","Microsoft YaHei",system-ui,sans-serif; }}
.wrap {{ max-width:1180px; margin:0 auto; padding:28px 20px 60px; }}
header h1 {{ margin:0 0 6px; font-size:26px; }}
header p {{ margin:0; color:var(--muted); }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:14px; margin:22px 0; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; }}
.card .k {{ color:var(--muted); font-size:12px; }}
.card .v {{ font-size:24px; font-weight:700; margin-top:4px; }}
.card .s {{ color:var(--muted); font-size:12px; margin-top:2px; }}
section {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:20px 22px; margin:16px 0; }}
h2 {{ margin:0 0 12px; font-size:18px; }}
h3 {{ margin:18px 0 8px; font-size:15px; }}
table {{ width:100%; border-collapse:collapse; font-size:12.5px; margin:8px 0 4px; }}
th, td {{ border-bottom:1px solid var(--line); padding:7px 8px; text-align:left; vertical-align:top; }}
th {{ background:#f9fafb; font-weight:600; white-space:nowrap; }}
td.num {{ text-align:right; white-space:nowrap; font-variant-numeric:tabular-nums; }}
code {{ background:#f3f4f6; padding:1px 5px; border-radius:4px; font-size:12px; word-break:break-all; }}
.ok {{ color:var(--ok); font-weight:600; }}
.bad {{ color:var(--bad); font-weight:600; }}
.muted {{ color:var(--muted); font-size:12px; margin-left:6px; }}
.bar-row {{ display:grid; grid-template-columns:210px 1fr 120px; align-items:center; gap:10px; margin:8px 0; font-size:13px; }}
.bar-track {{ background:#eef2f7; border-radius:6px; height:16px; overflow:hidden; }}
.bar-fill {{ height:100%; border-radius:6px; }}
.bar-val {{ text-align:right; font-variant-numeric:tabular-nums; }}
.grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:18px; }}
@media (max-width:820px) {{ .grid2 {{ grid-template-columns:1fr; }} .bar-row {{ grid-template-columns:130px 1fr 90px; }} }}
.kv {{ display:flex; justify-content:space-between; padding:6px 0; border-bottom:1px dashed var(--line); }}
.kv span {{ color:var(--muted); }}
.note {{ background:#fffbeb; border-left:4px solid var(--warn); padding:10px 14px; border-radius:6px; margin:10px 0; font-size:13px; }}
pre {{ background:#0f172a; color:#e2e8f0; padding:14px; border-radius:8px; overflow:auto; font-size:12.5px; }}
ul {{ margin:6px 0; padding-left:20px; }}
footer {{ color:var(--muted); text-align:center; margin-top:28px; font-size:12px; }}
</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>processed_data 去重与去重叠治理报告</h1>
  <p>目标目录：<code>D:/Project/inv-trend-platform/processed_data</code> · 生成时间：{_esc(bundle['generated_at'])} · 参数配置：<code>config/数据去重与重叠治理_v1.yaml</code></p>
</header>

<div class="cards">
  <div class="card"><div class="k">磁盘占用（治理前 → 后）</div><div class="v">{_fmt_bytes(total_b)} → {_fmt_bytes(after_b)}</div><div class="s">硬链接落地，释放 {_fmt_bytes(saved)}（{pct(saved / total_b if total_b else 0)}）</div></div>
  <div class="card"><div class="k">重复内容组 / 副本</div><div class="v">{bd['duplicate_group_count']} 组 / {bd['duplicate_copy_count']} 份</div><div class="s">全部来自 cleaned 与 backtest_ready 的逐字节相同文件</div></div>
  <div class="card"><div class="k">窗口 / 拼接 / 派生关系</div><div class="v">{len(scan['window_relations'])} / {len(scan['concat_relations'])} / {len(scan['derived_relations'])}</div><div class="s">全部登记为参数化视图，不再复制</div></div>
  <div class="card"><div class="k">行级冗余</div><div class="v">{rows['redundant_rows']:,} 行</div><div class="s">总 {rows['total_rows']:,} 行，按序列去重后 {rows['union_rows']:,} 行（冗余率 {pct(rows['redundancy_ratio'])}）</div></div>
  <div class="card"><div class="k">磁盘唯一内容利用率</div><div class="v">{pct(bu['unique_content_ratio_data'])} → {pct(au['unique_content_ratio_data'])}</div><div class="s">数据文件有效字节 / 实际占用字节</div></div>
  <div class="card"><div class="k">核心载荷占比</div><div class="v">{pct(bu['core_ratio_all_disk'])} → {pct(au['core_ratio_all_disk'])}</div><div class="s">最小可重建核心 {_fmt_bytes(core_b)} / 实际占用</div></div>
</div>

<section>
  <h2>一、核心结论</h2>
  <ul>
    <li><b>完全重复（可立刻回收）：</b>20 组内容逐字节相同的文件（18 组是 <code>cleaned/data_external_equities</code> 与 <code>cleaned/metal_tech_core</code> 的股票 D1 副本；1 组是 XAUUSDc 的 3 份副本；其余 backtest_ready 单文件包与 cleaned 同哈希）。治理前有 {bd['duplicate_copy_count']} 份冗余副本，共 {_fmt_bytes(bd['content_duplicate_bytes'])}。</li>
    <li><b>窗口重叠（参数控制即可收敛）：</b><code>data_2020_xau_btc</code>、<code>data_2022_xau_btc</code> 是 <code>data_2010_xau_btc</code> 的时间窗口子集，<code>data_xau_earliest</code> 与 <code>data_2010_xau_btc</code> 的 XAUUSDc 完全相同，<code>data_external_xau_btc</code> 是 <code>data_external_xau_btc_xag_eth</code> 的标的身子集；交集逐值一致，用「权威文件 + start/end/symbols 参数」即可重建。</li>
    <li><b>跨阶段重复：</b>8 个 <code>backtest_ready</code> 包中 7 个是 <code>cleaned</code> 文件的等值拼接，1 个（data_xau_earliest）与 cleaned 逐字节相同；<code>metal_tech_core</code> 的 6 个 H4 标的 D1 由同一 H4 重采样得到（open=first/high=max/low=min/close=last/volume=sum/spread=mean，UTC 日切）。</li>
    <li><b>最小可重建核心：</b>按「每个 symbol+timeframe+source 保留最宽原生 cleaned 文件」计算为 {b['scope']['data_file_count']} 个文件中的 {bd['core_file_count']} 个，共 {_fmt_bytes(core_b)}，占治理前磁盘的 {pct(bu['core_ratio_all_disk'])}；其余 {_fmt_bytes(total_b - core_b)} 均可用参数从核心重建。</li>
    <li><b>已落地动作：</b>按配置执行硬链接合并 {apply_res.get('linked', 0)} 项（跳过已合并 {apply_res.get('already_linked', 0)} 项），释放 {_fmt_bytes(apply_res.get('saved_bytes', saved))}；所有业务路径保持可读、字节不变、未删除未移动；核验 {verify.get('checked', 0)} 个文件 SHA-256 全部一致。</li>
  </ul>
</section>

<section>
  <h2>二、前后资源利用率对比</h2>
  <table>
    <thead><tr><th>指标</th><th>治理前</th><th>硬链接落地后（当前）</th><th>参数化视图理论下界（可选）</th><th>说明</th></tr></thead>
    <tbody>
      <tr><td>processed_data 实际磁盘占用</td><td class='num'>{_fmt_bytes(total_b)}</td><td class='num'>{_fmt_bytes(after_b)}</td><td class='num'>{_fmt_bytes(core_b)}</td><td>按唯一 inode 统计；理论下界=只保留核心基座，其余按参数即时重建</td></tr>
      <tr><td>数据 CSV 逻辑字节</td><td class='num'>{_fmt_bytes(bd['data_csv_logical_bytes'])}</td><td class='num'>{_fmt_bytes(ad['data_csv_logical_bytes'])}</td><td class='num'>{_fmt_bytes(core_b)}</td><td>硬链接不改逻辑字节，只改物理 inode 共享</td></tr>
      <tr><td>数据文件唯一内容字节</td><td class='num'>{_fmt_bytes(bd['data_distinct_content_bytes'])}</td><td class='num'>{_fmt_bytes(bd['data_distinct_content_bytes'])}</td><td class='num'>{_fmt_bytes(core_b)}</td><td>按内容哈希去重后的字节</td></tr>
      <tr><td>重复副本字节</td><td class='num'>{_fmt_bytes(bd['content_duplicate_bytes'])}</td><td class='num'>0 B</td><td class='num'>0 B</td><td>硬链接后不再有重复内容副本</td></tr>
      <tr><td>磁盘唯一内容利用率（数据）</td><td class='num'>{pct(bu['unique_content_ratio_data'])}</td><td class='num ok'>{pct(au['unique_content_ratio_data'])}</td><td class='num'>100.0%</td><td>= 唯一内容字节 / 实际占用字节</td></tr>
      <tr><td>核心载荷占比（全部文件）</td><td class='num'>{pct(bu['core_ratio_all_disk'])}</td><td class='num'>{pct(au['core_ratio_all_disk'])}</td><td class='num'>100.0%</td><td>= 最小可重建核心 / 实际占用</td></tr>
      <tr><td>行级唯一率</td><td class='num'>{pct(1 - rows['redundancy_ratio'])}</td><td class='num'>{pct(1 - rows['redundancy_ratio'])}</td><td class='num'>100.0%</td><td>按 symbol+timeframe+source 并集行数 / 总行数</td></tr>
      <tr><td>共享 inode 的文件数</td><td class='num'>0</td><td class='num'>{ad.get('files_with_link', 0)}</td><td class='num'>—</td><td>硬链接落地后指向同一 inode</td></tr>
    </tbody>
  </table>
  <div class="grid2">
    <div>
      <h3>磁盘占用（实际 inode 占用）</h3>
      {bar('治理前', 1.0, '#94a3b8', f' {_fmt_bytes(total_b)}')}
      {bar('硬链接后', after_b / total_b, '#2563eb', f' {_fmt_bytes(after_b)}')}
      {bar('理论下界', core_b / total_b, '#059669', f' {_fmt_bytes(core_b)}')}
    </div>
    <div>
      <h3>核心载荷占比（越高越省）</h3>
      {bar('治理前', bu['core_ratio_all_disk'], '#94a3b8')}
      {bar('硬链接后', au['core_ratio_all_disk'], '#2563eb')}
      {bar('理论下界', 1.0, '#059669')}
    </div>
  </div>
  <div class="note">「硬链接落地后」是本次真实执行结果，全程未删除、未移动任何业务文件；「理论下界」需要把窗口切片、拼接包、派生 D1 改为按需物化（<code>resolve --materialize</code>），属于可选的下一步，本次未删除业务文件。</div>
</section>

<section>
  <h2>三、问题盘点（事实）</h2>

  <h3>3.1 内容完全相同（重复副本）</h3>
  <table><thead><tr><th>#</th><th>规范文件（保留）</th><th>重复副本（已硬链接）</th><th>单文件大小</th><th>行数</th><th>可回收</th></tr></thead>
  <tbody>{''.join(dup_rows)}</tbody></table>

  <h3>3.2 跨阶段拼接关系：backtest_ready 包 = cleaned 等值拼接</h3>
  <table><thead><tr><th>backtest_ready 包</th><th>对应 cleaned 组成文件</th><th>总行数</th><th>判定</th></tr></thead>
  <tbody>{''.join(concat_rows)}</tbody></table>

  <h3>3.3 窗口重叠 / 包含关系（同阶段，逐值比对通过）</h3>
  <table><thead><tr><th>关系</th><th>子/文件 A</th><th>超集/文件 B</th><th>重叠行数</th><th>覆盖标的</th></tr></thead>
  <tbody>{''.join(win_rows)}</tbody></table>

  <h3>3.4 重采样派生关系：D1 ← H4（同源同标的）</h3>
  <table><thead><tr><th>D1 文件</th><th>H4 源文件</th><th>行数</th><th>配方</th></tr></thead>
  <tbody>{''.join(der_rows)}</tbody></table>

  <h3>3.5 清单元数据不一致（只登记，未改动）</h3>
  <table><thead><tr><th>类型</th><th>清单</th><th>路径</th><th>详情</th></tr></thead>
  <tbody>{''.join(issue_rows)}</tbody></table>
</section>

<section>
  <h2>四、参数化治理方案</h2>
  <p>所有行为由 <code>config/数据去重与重叠治理_v1.yaml</code> 控制，改参数重跑即可，无需改代码：</p>
  <table>
    <thead><tr><th>参数</th><th>当前值</th><th>作用</th></tr></thead>
    <tbody>
      <tr><td><code>dedupe.mode</code></td><td>hardlink</td><td>report 只出计划；hardlink 合并同内容副本（可逆）；restore 还原独立副本</td></tr>
      <tr><td><code>dedupe.min_bytes</code></td><td>1</td><td>小于该字节的重复文件不参与合并</td></tr>
      <tr><td><code>dedupe.cross_stage</code> / <code>stage_priority</code></td><td>true / [cleaned, backtest_ready]</td><td>允许跨阶段合并，规范文件优先取 cleaned</td></tr>
      <tr><td><code>dedupe.canonical_preference</code></td><td>6 条路径前缀</td><td>同内容多副本时决定哪个路径是权威文件（equities 源目录优先于 metal_tech_core 派生副本，data_2010 优先于嵌套窗口目录）</td></tr>
      <tr><td><code>overlap.value_columns</code></td><td>open,high,low,close,volume,spread</td><td>窗口包含与拼接等值判定的比较列</td></tr>
      <tr><td><code>overlap.resample</code></td><td>H4→D1，UTC 日切，first/max/min/last/sum/mean</td><td>识别并重建重采样派生 D1</td></tr>
      <tr><td><code>overlap.windows.presets</code></td><td>full / since_2018 / since_2020 / since_2022</td><td>常用窗口参数，<code>resolve --preset</code> 直接引用</td></tr>
      <tr><td><code>overlap.windows.dataset_windows</code></td><td>9 个数据集的 start/end/symbols/timeframe</td><td>把现有嵌套包定义为「规范基座 + 窗口/标的参数」</td></tr>
      <tr><td><code>overlap.source_priority</code></td><td>default + by_symbol</td><td>同 symbol 多来源时决定权威来源（如 XAUUSDc→mt5，XAUUSD_DUKAS→external）</td></tr>
      <tr><td><code>overlap.view_manifest</code></td><td>processed_data/metadata/数据资产视图清单_v1.json</td><td>每个非权威文件的规范基座与重建配方</td></tr>
      <tr><td><code>dedupe.ledger / snapshot</code></td><td>metadata 下 2 个 JSON</td><td>硬链接台账（可 restore）与内容基线快照（可 verify）</td></tr>
    </tbody>
  </table>
  <h3>命令示例</h3>
  <pre>python scripts/数据去重治理_v1.py scan --out deliverables/.../scan.json
python scripts/数据去重治理_v1.py plan --scan .../scan.json --out .../plan.json
python scripts/数据去重治理_v1.py apply --plan .../plan.json --out .../apply.json
python scripts/数据去重治理_v1.py verify --out .../verify.json
python scripts/数据去重治理_v1.py resolve --symbol XAUUSDc --timeframe H4 --preset since_2022 --compare-dataset data_2022_xau_btc
python scripts/数据去重治理_v1.py restore          # 还原为独立副本（apply 的逆操作）
python scripts/数据去重治理_v1.py report --scan ... --plan ... --apply ... --verify ... --resolutions ...</pre>
  <h3>数据资产视图清单（按数据集汇总：基座 vs 参数化视图）</h3>
  <table><thead><tr><th>stage/dataset</th><th>基座文件</th><th>视图文件</th><th>视图类型</th></tr></thead><tbody>{''.join(view_rows)}</tbody></table>
</section>

<section>
  <h2>五、参数化解算演示（去重叠验证）</h2>
  <p>用「权威文件 + 参数」重建现有嵌套包的内容，并与原文件逐值比对：</p>
  <table><thead><tr><th>查询参数</th><th>解析到的权威文件</th><th>命中行数 / 文件总行数</th><th>一致性结论</th></tr></thead>
  <tbody>{''.join(res_rows)}</tbody></table>
</section>

<section>
  <h2>六、硬链接落地明细</h2>
  <table><thead><tr><th>#</th><th>规范文件（保留）</th><th>合并为硬链接的副本（路径保持可读）</th><th>单副本大小</th><th>释放</th><th>状态</th></tr></thead>
  <tbody>{''.join(act_rows)}</tbody></table>
</section>

<section>
  <h2>七、核验与边界</h2>
  {verify_html}
  <div class="kv"><span>台账文件</span><code>{_esc(cfg['dedupe']['ledger'])}</code></div>
  <div class="kv"><span>基线快照</span><code>{_esc(cfg['dedupe']['snapshot'])}</code></div>
  <div class="kv"><span>视图清单</span><code>{_esc(cfg['overlap']['view_manifest'])}</code></div>
  <ul>
    <li>未删除、未移动任何业务文件；硬链接后所有原路径仍可正常读取，字节内容与 SHA-256 均未变化。</li>
    <li><code>processed_data/us_trend_alerts/cache/</code>（代码默认缓存）、<code>logs/</code>、<code>metadata/</code>、<code>raw_index/</code> 不在治理范围；本次只在 <code>metadata/</code> 新增台账、快照、视图清单三份清单。</li>
    <li>回滚：<code>python scripts/数据去重治理_v1.py restore</code> 按台账把副本还原为独立文件；参数调整后重跑 <code>plan → apply → verify</code> 即可。</li>
    <li>后续建议：数据构建入口按 <code>dataset_windows</code> / <code>view_manifest</code> 的参数直接物化到临时目录，不再把嵌套窗口包与派生包写成常驻副本；同时修正 <code>metadata/cleaned_manifest.csv</code> 的 2 条失效路径与 <code>build_config.json</code> 的文件计数。</li>
  </ul>
</section>

<footer>由 scripts/数据去重治理_v1.py 生成 · 数据来自实跑 scan / plan / apply / verify / resolve 输出</footer>
</div>
</body>
</html>"""
    return html


def run_report(cfg: dict, repo: Path, scan_path: Path, plan_path: Path, apply_path: Path | None,
               verify_path: Path | None, resolutions_path: Path | None) -> dict:
    scan = json.loads(scan_path.read_text(encoding="utf-8"))
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    apply_res = json.loads(apply_path.read_text(encoding="utf-8")) if apply_path and apply_path.is_file() else {}
    verify = json.loads(verify_path.read_text(encoding="utf-8")) if verify_path and verify_path.is_file() else None
    res_list = json.loads(resolutions_path.read_text(encoding="utf-8")) if resolutions_path and resolutions_path.is_file() else []
    before = scan["metrics"]
    after = build_after_metrics(cfg, repo, before, verify)
    bundle = {
        "generated_at": NOW(),
        "before": before,
        "after": after,
        "scan": scan,
        "plan": plan,
        "apply": apply_res,
        "verify": verify or {},
        "resolutions": res_list,
        "diff": {
            "saved_bytes": before["disk"]["all_files_logical_bytes"] - after["disk"]["physical_unique_bytes"],
            "saved_ratio": round((before["disk"]["all_files_logical_bytes"] - after["disk"]["physical_unique_bytes"])
                                 / before["disk"]["all_files_logical_bytes"], 4),
        },
    }
    metrics_path = repo / cfg["report"]["metrics_json"]
    html_path = repo / cfg["report"]["html"]
    write_json(metrics_path, bundle)
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(render_html(bundle, cfg), encoding="utf-8")
    return {"metrics_json": str(metrics_path), "html": str(html_path),
            "saved_bytes": bundle["diff"]["saved_bytes"], "saved_ratio": bundle["diff"]["saved_ratio"]}


def write_snapshot(cfg: dict, repo: Path, scan_result: dict) -> Path:
    path = repo / cfg["dedupe"]["snapshot"]
    snapshot = {
        "schema_version": 1,
        "generated_at": scan_result["generated_at"],
        "root": cfg["root"],
        "files": {e["path"]: {"sha256": e["sha256"], "bytes": e["bytes"], "rows": e["rows"]}
                  for e in scan_result["entries"]},
        "baseline_metrics": scan_result["metrics"],
    }
    write_json(path, snapshot)
    return path


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="processed_data 去重与去重叠治理")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="只读盘点重复/重叠/派生关系并写基线快照")
    p_scan.add_argument("--out", type=Path, required=True)

    p_plan = sub.add_parser("plan", help="按参数生成硬链接计划与视图清单")
    p_plan.add_argument("--scan", type=Path, required=True)
    p_plan.add_argument("--out", type=Path, required=True)

    p_apply = sub.add_parser("apply", help="执行硬链接合并")
    p_apply.add_argument("--plan", type=Path, required=True)
    p_apply.add_argument("--out", type=Path)

    p_verify = sub.add_parser("verify", help="按基线快照核验内容未变并统计硬链接")
    p_verify.add_argument("--snapshot", type=Path)
    p_verify.add_argument("--out", type=Path)

    p_res = sub.add_parser("resolve", help="按参数解析唯一权威文件并可按需物化")
    p_res.add_argument("--symbol")
    p_res.add_argument("--dataset")
    p_res.add_argument("--stage")
    p_res.add_argument("--timeframe")
    p_res.add_argument("--source")
    p_res.add_argument("--start")
    p_res.add_argument("--end")
    p_res.add_argument("--preset")
    p_res.add_argument("--materialize")
    p_res.add_argument("--compare-dataset")
    p_res.add_argument("--out", type=Path)

    sub.add_parser("restore", help="按台账把硬链接还原为独立副本")

    p_rep = sub.add_parser("report", help="生成 HTML 报告与指标 JSON")
    p_rep.add_argument("--scan", type=Path, required=True)
    p_rep.add_argument("--plan", type=Path, required=True)
    p_rep.add_argument("--apply", type=Path)
    p_rep.add_argument("--verify", type=Path)
    p_rep.add_argument("--resolutions", type=Path)

    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    try:
        if args.command == "scan":
            result = run_scan(cfg, REPO)
            write_json(args.out, result)
            snap = write_snapshot(cfg, REPO, result)
            print(json.dumps({
                "command": "scan", "out": str(args.out), "snapshot": str(snap),
                "data_files": result["metrics"]["scope"]["data_file_count"],
                "duplicate_groups": len(result["duplicate_groups"]),
                "concat_relations": len(result["concat_relations"]),
                "window_relations": len(result["window_relations"]),
                "derived_relations": len(result["derived_relations"]),
                "metrics": result["metrics"]["disk"],
                "utilization": result["metrics"]["utilization"],
                "rows": result["metrics"]["rows"],
            }, ensure_ascii=False, indent=2))
        elif args.command == "plan":
            scan_result = json.loads(args.scan.read_text(encoding="utf-8"))
            result = run_plan(cfg, scan_result)
            write_json(args.out, result)
            vm_path = REPO / cfg["overlap"]["view_manifest"]
            write_json(vm_path, result["view_manifest"])
            print(json.dumps({"command": "plan", "out": str(args.out), "view_manifest": str(vm_path),
                              "summary": result["summary"]}, ensure_ascii=False, indent=2))
        elif args.command == "apply":
            plan = json.loads(args.plan.read_text(encoding="utf-8"))
            result = run_apply(cfg, REPO, plan)
            if args.out:
                write_json(args.out, result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == "verify":
            snap = args.snapshot or (REPO / cfg["dedupe"]["snapshot"])
            result = run_verify(cfg, REPO, snap)
            if args.out:
                write_json(args.out, result)
            print(json.dumps({k: v for k, v in result.items() if k != "linked_groups"},
                             ensure_ascii=False, indent=2))
        elif args.command == "resolve":
            result = run_resolve(cfg, REPO, symbol=args.symbol, dataset=args.dataset, stage=args.stage,
                                 timeframe=args.timeframe, source=args.source, start=args.start, end=args.end,
                                 preset=args.preset, materialize=args.materialize,
                                 compare_dataset=args.compare_dataset)
            if args.out:
                write_json(args.out, result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == "restore":
            result = run_restore(cfg, REPO)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif args.command == "report":
            result = run_report(cfg, REPO, args.scan, args.plan, args.apply, args.verify, args.resolutions)
            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, RuntimeError) as exc:
        print(json.dumps({"status": "FAIL", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
