"""运维只读视图：心跳健康 + 事件快照。

webapi 禁止 import monitoring/sqlite3，因此这里**只读 CLI 导出的 JSON 文件**：

* 心跳由 ``inv-trend ops run-once --allow-empty`` 写入
  ``outputs/ops/心跳.json``；
* 事件快照由 ``inv-trend ops events --write`` 写入
  ``outputs/ops/事件快照_v1.json``（CLI 侧用 EventStore 读 sqlite）。

文件缺失/损坏一律 ``unavailable`` + 明确命令提示，不伪造「健康」或「无事件」。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

__all__ = ["health_view", "events_view"]

HEALTH_MISSING_REASON = "尚未生成心跳：先运行 `inv-trend ops run-once --allow-empty`（有任务配置时去掉 --allow-empty）"
EVENTS_MISSING_REASON = "尚未导出事件快照：先运行 `inv-trend ops events --write`"


def _text(value: Any) -> str | None:
    """事件展示字段只接受标量；嵌套对象/数组（如误把行情 dict 放进 market）归一为 None。"""

    if value is None or isinstance(value, (dict, list)):
        return None
    text = str(value).strip()
    return text or None


def _read_json(path: Path | str | None) -> tuple[dict | None, str | None]:
    if path is None:
        return None, "未配置运维状态文件路径"
    target = Path(path)
    if not target.is_file():
        return None, f"文件不存在：{target}"
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"文件不可读：{exc.__class__.__name__}"
    if not isinstance(payload, Mapping):
        return None, "文件结构异常（顶层不是对象）"
    return dict(payload), None


def health_view(path: Path | str | None) -> dict:
    """心跳三态：``ok`` / ``degraded``（有连续失败）/ ``unavailable``。"""

    payload, error = _read_json(path)
    if payload is None:
        reason = error or HEALTH_MISSING_REASON
        if path is not None and not Path(path).is_file():
            reason = HEALTH_MISSING_REASON
        return {
            "status": "unavailable",
            "reason": reason,
            "last_run": None,
            "last_ok": None,
            "consecutive_failures": None,
            "tasks": [],
            "gaps": [reason],
        }

    raw_tasks = payload.get("tasks")
    tasks: list[dict] = []
    if isinstance(raw_tasks, Mapping):
        for name, task in raw_tasks.items():
            if not isinstance(task, Mapping):
                continue
            tasks.append({
                "name": str(name),
                "status": task.get("last_status") or task.get("status"),
                "last_run": task.get("last_run"),
            })
    elif isinstance(raw_tasks, list):
        for task in raw_tasks:
            if isinstance(task, Mapping):
                tasks.append({
                    "name": str(task.get("name") or ""),
                    "status": task.get("last_status") or task.get("status"),
                    "last_run": task.get("last_run"),
                })

    failures = payload.get("consecutive_failures")
    try:
        failures_int = int(failures) if failures is not None else 0
    except (TypeError, ValueError):
        failures_int = 0

    last_run = payload.get("last_run")
    last_ok = payload.get("last_ok")
    gaps: list[str] = []
    if not last_run:
        gaps.append("心跳缺少 last_run 字段，无法确认最近一次调度时间")

    if failures_int > 0:
        status = "degraded"
        reason = f"调度连续失败 {failures_int} 次，请查看任务错误与日志"
    else:
        status = "ok"
        reason = None

    return {
        "status": status,
        "reason": reason,
        "last_run": last_run,
        "last_ok": last_ok,
        "consecutive_failures": failures_int,
        "tasks": tasks,
        "gaps": gaps,
    }


def events_view(path: Path | str | None, limit: int = 50) -> dict:
    """读取 CLI 导出的统一事件行；文件缺失 → unavailable，空数组 → empty。"""

    payload, error = _read_json(path)
    if payload is None:
        reason = error or EVENTS_MISSING_REASON
        if path is not None and not Path(path).is_file():
            reason = EVENTS_MISSING_REASON
        return {
            "status": "unavailable",
            "reason": reason,
            "as_of": None,
            "rows": [],
            "total": 0,
            "gaps": [reason],
        }

    raw_rows = payload.get("rows")
    if raw_rows is None and isinstance(payload.get("events"), list):
        raw_rows = payload["events"]
    if not isinstance(raw_rows, list):
        return {
            "status": "unavailable",
            "reason": "事件快照结构异常（rows 不是数组）",
            "as_of": payload.get("generated_at") or payload.get("as_of"),
            "rows": [],
            "total": 0,
            "gaps": ["事件快照结构异常：缺少 rows 数组"],
        }

    rows: list[dict] = []
    for item in raw_rows:
        if not isinstance(item, Mapping):
            continue
        rows.append({
            "ts": _text(item.get("ts") or item.get("evaluated_at") or item.get("time")),
            "level": _text(item.get("level") or item.get("severity")),
            "kind": _text(item.get("kind") or item.get("event_kind")),
            "market": _text(item.get("market")),
            "symbol": _text(item.get("symbol")),
            "message": _text(item.get("message") or item.get("summary") or item.get("code")),
        })

    total = payload.get("total")
    if not isinstance(total, int):
        total = len(rows)

    limit = max(1, min(int(limit or 50), 1000))
    rows = rows[:limit]

    if not rows:
        return {
            "status": "empty",
            "reason": "事件快照已导出，但最近没有事件记录",
            "as_of": payload.get("generated_at") or payload.get("as_of"),
            "rows": [],
            "total": total,
            "gaps": [],
        }

    return {
        "status": "ok",
        "reason": None,
        "as_of": payload.get("generated_at") or payload.get("as_of"),
        "rows": rows,
        "total": total,
        "gaps": list(payload.get("gaps") or []),
    }
