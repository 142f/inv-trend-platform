"""基本面与估值面板：只读 `artifacts/fundamentals/latest.json`（SEC EDGAR companyfacts）。

口径约束（写死在这里，前后端都不得自行推断）：

* 数据源只覆盖美股（``market == "US"``）。A 股 / 港股没有基本面产物，
  一律返回 ``status="unavailable"`` 并给出原因，**绝不补零、不估算、不用美股数据顶替**。
* 估值分位用「同一市场全库横截面中位排名百分位」：把全库 PE 升序排列，本标的
  落在第 P 百分位（P 越低越便宜）。当前没有个股历史 PE 序列，因此**不声称是
  时间序列分位**，字段名与文案都写明是横截面口径。
* 缺失字段进 ``missing``，页面上必须显示「源未提供」而不是留空。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping

from inv_trend.webapi import service

SCHEMA = "fundamentals_panel/v1"
SOURCE_SCOPE_NOTE = "SEC EDGAR companyfacts 仅覆盖美股（US）；A 股 / 港股基本面数据源未接入"
MIN_PERCENTILE_SAMPLE = 20

# (字段名, 展示名, 小数位, 单位后缀)
FIELD_SPECS: tuple[tuple[str, str, int, str], ...] = (
    ("eps", "每股收益（TTM）", 2, ""),
    ("fcf_per_share", "每股自由现金流", 2, ""),
    ("book_value_per_share", "每股净资产", 2, ""),
    ("dividend_per_share", "每股股息", 2, ""),
    ("pe", "市盈率", 2, " 倍"),
    ("price", "计算用股价", 2, ""),
)

_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, dict]] = {}


class FundamentalsMissing(RuntimeError):
    """基本面产物不存在或不可解析。"""


def load_fundamentals(path: Path | str | None) -> dict:
    """按 mtime 缓存的只读加载；文件缺失或坏 JSON 抛 ``FundamentalsMissing``。"""

    if path is None:
        raise FundamentalsMissing("未配置基本面产物路径")
    target = Path(path)
    if not target.is_file():
        raise FundamentalsMissing(f"基本面产物缺失: {target.name}")
    key = str(target.resolve())
    mtime = target.stat().st_mtime
    with _cache_lock:
        hit = _cache.get(key)
        if hit and hit[0] == mtime:
            return hit[1]
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FundamentalsMissing(f"基本面产物不可解析: {target.name}（{exc.__class__.__name__}）") from exc
    if not isinstance(payload, Mapping) or not isinstance(payload.get("rows"), Mapping):
        raise FundamentalsMissing(f"基本面产物结构异常: {target.name}")
    document = dict(payload)
    with _cache_lock:
        _cache[key] = (mtime, document)
    return document


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def percentile_map(rows: Mapping[str, Mapping[str, Any]]) -> dict[str, float]:
    """PE 横截面中位排名百分位：``(小于数 + 0.5 × 相等数) / 样本数 × 100``。

    仅统计 PE 为正的样本（亏损公司 PE 无意义，不参与排序，也不被当成 0）。
    """

    values = sorted(
        value
        for value in (_number(row.get("pe")) for row in rows.values())
        if value is not None and value > 0
    )
    if not values:
        return {}
    total = len(values)
    result: dict[str, float] = {}
    for symbol, row in rows.items():
        pe = _number(row.get("pe"))
        if pe is None or pe <= 0:
            continue
        below = sum(1 for item in values if item < pe)
        equal = sum(1 for item in values if item == pe)
        result[str(symbol).upper()] = round((below + 0.5 * equal) / total * 100.0, 1)
    return result


def _median(values: Iterable[float]) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def _unavailable(market: str, symbol: str, reason: str, *, as_of: str | None = None) -> dict:
    return {
        "schema": SCHEMA,
        "market": market,
        "symbol": symbol,
        "status": "unavailable",
        "reason": reason,
        "as_of": as_of,
        "fields": [],
        "missing": [],
        "valuation": {"status": "unavailable", "reason": reason},
        "peers": {"cheaper": [], "richer": [], "basis": None},
        "data_time": {},
        "source": None,
        "source_url": None,
        "gaps": [reason],
    }


def _name_map(quote_rows: Iterable[Mapping[str, Any]], market: str) -> dict[str, str]:
    names: dict[str, str] = {}
    for row in quote_rows:
        row_market, row_symbol = service.canonical_symbol(str(row.get("market", "")), str(row.get("symbol", "")))
        if row_market != market:
            continue
        names[row_symbol.upper()] = str(row.get("name") or row_symbol)
    return names


def fundamentals_panel(
    market: str,
    symbol: str,
    document: Mapping[str, Any] | None,
    quote_rows: Iterable[Mapping[str, Any]] = (),
) -> dict:
    """把一个标的的基本面 + 估值分位 + 同侪对比整理成前端可直接渲染的结构。"""

    key_market, key_symbol = service.canonical_symbol(market, symbol)
    key_symbol = key_symbol.upper()
    if key_market != "US":
        return _unavailable(key_market, key_symbol, f"{SOURCE_SCOPE_NOTE}；{key_market} 股基本面暂不可用")
    if not document:
        return _unavailable(key_market, key_symbol, "基本面产物未生成（artifacts/fundamentals/latest.json 缺失）")

    rows = document.get("rows") or {}
    as_of = document.get("as_of")
    row = rows.get(key_symbol) if isinstance(rows, Mapping) else None
    if not isinstance(row, Mapping):
        return _unavailable(
            key_market, key_symbol, f"{key_symbol} 不在基本面产物覆盖清单内（本期 {len(rows)} 只美股）", as_of=as_of
        )

    fields: list[dict] = []
    missing: list[str] = []
    for field, label, digits, suffix in FIELD_SPECS:
        raw = _number(row.get(field))
        if raw is None:
            missing.append(field)
            fields.append({"key": field, "label": label, "value": service.NULL_TEXT, "raw": None, "text": "源未提供"})
            continue
        fields.append({
            "key": field,
            "label": label,
            "value": service.fmt_number(raw, digits) + suffix,
            "raw": raw,
            "text": None,
        })
    for field in row.get("missing") or []:
        if str(field) not in missing:
            missing.append(str(field))

    percentiles = percentile_map(rows)
    pe = _number(row.get("pe"))
    peers_all = {
        str(name).upper(): value
        for name, value in ((str(n).upper(), _number(r.get("pe"))) for n, r in rows.items())
        if value is not None and value > 0
    }
    median_pe = _median(peers_all.values())
    percentile = percentiles.get(key_symbol)
    if pe is None or pe <= 0:
        valuation = {
            "status": "unavailable",
            "reason": "该标的 PE 缺失或为负（亏损），不参与横截面分位",
            "pe": pe,
            "median_pe": round(median_pe, 2) if median_pe is not None else None,
            "sample": len(peers_all),
        }
    elif percentile is None or len(peers_all) < MIN_PERCENTILE_SAMPLE:
        valuation = {
            "status": "insufficient",
            "reason": f"横截面样本不足（{len(peers_all)} < {MIN_PERCENTILE_SAMPLE}），分位不可计算",
            "pe": round(pe, 2),
            "median_pe": round(median_pe, 2) if median_pe is not None else None,
            "sample": len(peers_all),
        }
    else:
        premium = (pe / median_pe - 1.0) * 100.0 if median_pe else None
        valuation = {
            "status": "ok",
            "pe": round(pe, 2),
            "pe_percentile": percentile,
            "percentile_scope": f"美股全库横截面 {len(peers_all)} 只（PE 升序中位排名）",
            "percentile_basis": "cross_section",
            "median_pe": round(median_pe, 2),
            "premium_to_median_pct": round(premium, 1) if premium is not None else None,
            "sample": len(peers_all),
            "reason": None,
        }

    names = _name_map(quote_rows, key_market)
    ordered = sorted(peers_all.items(), key=lambda item: item[1])
    if pe is None or pe <= 0:
        cheaper: list[dict] = []
        richer: list[dict] = []
    else:
        cheaper = [
            {"symbol": name, "market": key_market, "name": names.get(name, name), "pe": round(value, 2)}
            for name, value in ordered
            if value < pe and name != key_symbol
        ][-3:]
        richer = [
            {"symbol": name, "market": key_market, "name": names.get(name, name), "pe": round(value, 2)}
            for name, value in ordered
            if value > pe and name != key_symbol
        ][:3]

    data_time = {
        "fiscal_end": row.get("fiscal_end"),
        "filed": row.get("filed"),
        "form": row.get("form"),
        "as_of": as_of or row.get("as_of"),
        "generated_at_utc": document.get("generated_at_utc"),
    }
    gaps: list[str] = []
    if missing:
        gaps.append("源未提供的字段：" + "、".join(missing))
    if not cheaper and not richer:
        gaps.append("同侪对比样本为空（全库 PE 均不可用）")
    gaps.append("无行业分类字段，同侪对比按美股全库而非同行业")

    return {
        "schema": SCHEMA,
        "market": key_market,
        "symbol": key_symbol,
        "status": "ok" if row.get("status") != "unavailable" else "unavailable",
        "reason": None if row.get("status") != "unavailable" else "SEC 记录不完整，仅部分字段可用",
        "as_of": as_of or row.get("as_of"),
        "fields": fields,
        "missing": missing,
        "valuation": valuation,
        "peers": {"cheaper": cheaper, "richer": richer, "basis": "美股全库按 PE 升序（非行业口径）"},
        "data_time": data_time,
        "source": row.get("source") or document.get("source"),
        "source_url": row.get("source_url"),
        "gaps": gaps,
        "scope_note": SOURCE_SCOPE_NOTE,
    }