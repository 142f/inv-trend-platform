"""`inv-trend ops`：调度单轮执行、健康检查与事件导出（运维闭环的 CLI 入口）。

    inv-trend ops run-once [--config 任务配置.json] [--state 心跳.json]
    inv-trend ops health   [--state 心跳.json]
    inv-trend ops events --write [--db 监控事件.sqlite3] [--output 事件快照.json]

调度本身在 ``inv_trend.monitoring.调度`` 里，是纯逻辑 + 可注入时钟；这里只负责把
配置/心跳路径接上，并把结果打印成人能读的几行字。没有配置时退化为一次「空跑」，
用于确认心跳文件可写、健康状态可读。

事件导出读的是 ``monitoring`` 的 sqlite（CLI 允许 import monitoring），写出的统一
JSON 供只读 webapi 的 ``/api/ops/events`` 消费；数据库或事件表缺失时打印原因并
返回 1，**不写空文件假装没有事件**。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

DEFAULT_STATE = Path("outputs") / "ops" / "心跳.json"
DEFAULT_EVENTS_DB = Path("outputs") / "趋势监控" / "监控事件.sqlite3"
DEFAULT_EVENTS_OUTPUT = Path("outputs") / "ops" / "事件快照_v1.json"
#: EventStore.rows 允许的事件类表；默认取真实存在的 ``events`` 表。
EVENT_TABLE_CANDIDATES = ("events",)


def _cmd_run_once(args: argparse.Namespace) -> int:
    from inv_trend.monitoring.调度 import run_schedule_once

    if not args.config and not args.allow_empty:
        # 没有任务配置就不要假装跑过一轮：明确告诉使用者缺什么
        print("缺少任务配置：请用 --config 指定任务清单，或加 --allow-empty 做空跑自检。", file=sys.stderr)
        return 2
    payload = run_schedule_once(
        config_path=args.config,
        state_path=args.state,
        tasks=None if args.config else [],
    )
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return 0 if payload.get("status") in {"ok", "stale"} else 1
    print(f"调度状态：{payload.get('status')}")
    for result in payload.get("results") or []:
        print(f"  - {result.get('task')}: {result.get('status')}（尝试 {result.get('attempts')} 次）{result.get('error') or ''}")
    health = payload.get("health") or {}
    print(f"健康：{'正常' if health.get('healthy') else '异常'} · 心跳 {payload.get('state_path')}")
    return 0 if payload.get("status") in {"ok", "stale"} else 1


def _cmd_health(args: argparse.Namespace) -> int:
    path = Path(args.state)
    if not path.is_file():
        print(f"心跳文件不存在：{path}（说明该机器还没跑过 ops run-once）", file=sys.stderr)
        return 1
    payload = json.loads(path.read_text(encoding="utf-8"))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"心跳文件：{path}")
    print(f"最后运行：{payload.get('last_run') or '—'}")
    print(f"最后成功：{payload.get('last_ok') or '—'}")
    print(f"连续失败：{payload.get('consecutive_failures', 0)}")
    for name, task in (payload.get("tasks") or {}).items():
        print(f"  - {name}: {task.get('status') or '—'}（{task.get('last_run') or '—'}）")
    return 0


def _pick_event_table(db_path: Path, requested: str | None) -> str:
    """默认在候选表里挑真实存在的那张；显式 --table 时直接校验存在性。"""

    if requested:
        with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        if requested not in tables:
            raise ValueError(f"事件表 {requested!r} 不存在；库内表：{sorted(tables)}")
        return requested

    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    for candidate in EVENT_TABLE_CANDIDATES:
        if candidate in tables:
            return candidate
    raise ValueError(
        f"未找到事件表（候选：{EVENT_TABLE_CANDIDATES}）；库内表：{sorted(tables)}"
    )


def _event_message(payload: dict, code: str | None) -> str:
    details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
    for key in ("message", "reason", "status", "summary"):
        value = details.get(key)
        if value:
            return str(value)
    return str(payload.get("code") or code or payload.get("kind") or "事件")


def _cmd_events(args: argparse.Namespace) -> int:
    """从监控 sqlite 导出最近事件为统一 JSON 快照；缺库/缺表返回 1 且不落文件。"""

    if not getattr(args, "write", False):
        print("事件导出需要显式加 --write：inv-trend ops events --write", file=sys.stderr)
        return 2

    db_path = Path(args.db)
    output_path = Path(args.output)
    if not db_path.is_file():
        print(
            f"监控事件数据库不存在：{db_path}；请先运行监控链路生成事件，"
            "或用 --db 指定正确路径。未写出事件快照。",
            file=sys.stderr,
        )
        return 1

    try:
        table = _pick_event_table(db_path, args.table)
        # 延迟导入：只有真正导出时才需要 monitoring 包与 sqlite 写连接初始化。
        from inv_trend.monitoring.事件存储 import EventStore

        store = EventStore(db_path, purpose="live")
        event_rows = store.rows(table, limit=args.limit)
        decision_rows = store.rows("decisions", limit=max(args.limit, 1000))
    except Exception as exc:  # noqa: BLE001 - CLI 边界：打印明确原因，不写空文件
        print(f"读取监控事件失败：{exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 1

    decision_by_id: dict[str, dict] = {}
    for row in decision_rows:
        decision_id = row.get("decision_id")
        if not decision_id:
            continue
        market = None
        try:
            decision_payload = json.loads(row.get("payload") or "{}")
            if isinstance(decision_payload, dict):
                # 部分 DATA_HEALTH 决策把整段行情对象塞进 market，这里只接受
                # 市场代码字符串；对象/缺失一律归一为 None，避免前端拿到嵌套对象。
                raw_market = decision_payload.get("market")
                if isinstance(raw_market, str) and raw_market.strip():
                    market = raw_market.strip()
                elif isinstance(raw_market, dict):
                    inner = raw_market.get("market")
                    if isinstance(inner, str) and inner.strip():
                        market = inner.strip()
        except (TypeError, json.JSONDecodeError):
            market = None
        decision_by_id[decision_id] = {
            "ts": row.get("evaluated_at"),
            "market": market,
            "symbol": row.get("symbol"),
        }

    rows: list[dict] = []
    for event in event_rows:
        try:
            payload = json.loads(event.get("payload") or "{}")
        except (TypeError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        decision = decision_by_id.get(event.get("decision_id")) or {}
        rows.append({
            "ts": decision.get("ts"),
            "level": event.get("severity") or payload.get("severity"),
            "kind": event.get("kind") or payload.get("kind"),
            "market": decision.get("market"),
            "symbol": decision.get("symbol"),
            "message": _event_message(payload, event.get("code")),
        })

    output_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot = {
        "schema": "ops-events/v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "as_of": rows[0]["ts"] if rows else None,
        "source_db": str(db_path),
        "table": table,
        "total": len(rows),
        "rows": rows,
    }
    # 直接写 JSON 是 CLI 导出站点（tests/unit/test_json_write_allowlist.py 已登记）。
    output_path.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    print(f"已导出 {len(rows)} 条事件到 {output_path}（来源 {db_path}::{table}）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="inv-trend ops", description="调度与告警：单轮执行 / 健康检查 / 事件导出")
    sub = parser.add_subparsers(dest="action", metavar="<action>")

    run_once = sub.add_parser("run-once", help="执行一轮到期任务并写心跳")
    run_once.add_argument("--config", default=None, help="任务清单 JSON 路径")
    run_once.add_argument("--state", default=str(DEFAULT_STATE), help="心跳文件路径")
    run_once.add_argument("--allow-empty", action="store_true", help="无任务也执行一轮（自检心跳写入）")
    run_once.add_argument("--json", action="store_true")

    health = sub.add_parser("health", help="读取心跳并打印健康摘要")
    health.add_argument("--state", default=str(DEFAULT_STATE))
    health.add_argument("--json", action="store_true")

    events = sub.add_parser("events", help="从监控 sqlite 导出统一事件快照 JSON（配合 --write）")
    events.add_argument("--write", action="store_true", help="执行导出并写文件（当前唯一动作）")
    events.add_argument("--db", default=str(DEFAULT_EVENTS_DB), help="监控事件 sqlite 路径")
    events.add_argument("--output", default=str(DEFAULT_EVENTS_OUTPUT), help="事件快照输出路径")
    events.add_argument("--table", default=None, help="事件表名（默认自动选择 events）")
    events.add_argument("--limit", type=int, default=50, help="最多导出条数（1-1000）")
    return parser


_ACTIONS = {"run-once": _cmd_run_once, "health": _cmd_health, "events": _cmd_events}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.action:
        parser.print_help()
        return 2
    try:
        return _ACTIONS[args.action](args)
    except Exception as exc:
        print(f"运维命令失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())