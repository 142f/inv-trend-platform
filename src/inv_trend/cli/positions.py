"""`inv-trend positions`：持仓台账的登记、成交确认、平仓与复盘。

只做四件事，全部落在同一份追加式台账上（默认 ``outputs/positions/持仓台账_v1.jsonl``）：

    inv-trend positions list     [--ledger 路径] [--json]
    inv-trend positions open     SYMBOL MARKET --side buy|sell --qty N --price P [--stop S] [--ref R]
    inv-trend positions fill     SYMBOL MARKET --fill-id ID --qty N --price P [--fees F] [--reject 原因]
    inv-trend positions close    SYMBOL --price P --reason 文本 [--market M]
    inv-trend positions review   [--marks-from-snapshot 路径] [--output 目录]
    inv-trend positions snapshot [--ledger 路径] [--json]

所有金额与数量都由台账模块计算，CLI 不重算、不四舍五入，也不在缺数据时补默认值。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

DEFAULT_LEDGER = Path("outputs") / "positions" / "持仓台账_v1.jsonl"
DEFAULT_SNAPSHOT = Path("outputs") / "positions" / "持仓快照_v1.json"


def _ledger(path: str | Path | None):
    from inv_trend.application.positions.ledger import PositionLedger

    return PositionLedger(Path(path) if path else DEFAULT_LEDGER)


def _marks_from_snapshot(snapshot_dir: Path) -> dict[tuple[str, str], float]:
    """从快照 quotes/indices 取收盘价；缺失就跳过（不猜价）。"""

    marks: dict[tuple[str, str], float] = {}
    for name in ("quotes.json", "indices.json"):
        target = snapshot_dir / name
        if not target.is_file():
            continue
        payload = json.loads(target.read_text(encoding="utf-8"))
        for row in payload.get("rows") or []:
            close = row.get("close")
            if close is None:
                continue
            try:
                marks[(str(row.get("symbol") or "").upper(), str(row.get("market") or "").upper())] = float(close)
            except (TypeError, ValueError):
                continue
    return marks


def _print(payload: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
        return
    print(json.dumps(payload, ensure_ascii=False, default=str))


def _cmd_list(args: argparse.Namespace) -> int:
    ledger = _ledger(args.ledger)
    positions = ledger.replay()
    rows = [
        {
            "symbol": position.symbol,
            "market": position.market,
            "qty": position.qty,
            "avg_price": round(position.avg_price, 4),
            "realized_pnl": round(position.realized_pnl, 2),
            "fees_paid": round(position.fees_paid, 2),
            "opened_at": position.opened_at.isoformat(),
        }
        for position in positions.values()
    ]
    if args.json:
        _print({"count": len(rows), "positions": rows}, True)
        return 0
    if not rows:
        print("台账已加载，当前没有未平仓持仓。")
        return 0
    print(f"{'标的':<12}{'市场':<6}{'数量':>10}{'均价':>12}{'已实现盈亏':>14}")
    for row in rows:
        print(f"{row['symbol']:<12}{row['market']:<6}{row['qty']:>10.0f}{row['avg_price']:>12.2f}{row['realized_pnl']:>14.2f}")
    print(f"合计 {len(rows)} 笔")
    return 0


def _cmd_open(args: argparse.Namespace) -> int:
    ledger = _ledger(args.ledger)
    event = ledger.open_from_signal(
        args.symbol,
        args.market,
        args.side,
        args.qty,
        args.price,
        args.stop,
        args.ref or f"manual-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
    )
    _print({"event": "intent", "recorded": event, "note": "意图不代表已成交，成交后请用 positions fill 确认"}, args.json)
    return 0


def _cmd_fill(args: argparse.Namespace) -> int:
    from inv_trend.application.positions.ledger import Fill

    ledger = _ledger(args.ledger)
    fill = Fill(
        fill_id=args.fill_id,
        symbol=args.symbol,
        market=args.market,
        side=args.side,
        qty=args.qty,
        price=args.price,
        fees=args.fees or 0.0,
        filled_at=args.filled_at or datetime.now(timezone.utc).isoformat(),
        broker_ref=args.broker_ref,
        note=args.note,
    )
    if args.reject:
        result = ledger.confirm_fill(fill, status="rejected", reason=args.reject)
        _print({"event": "rejected", "result": result}, args.json)
        return 0
    result = ledger.confirm_fill(fill)
    _print({"event": "filled", "result": result}, args.json)
    return 0


def _cmd_close(args: argparse.Namespace) -> int:
    ledger = _ledger(args.ledger)
    result = ledger.close(args.symbol, args.price, args.reason, market=args.market)
    _print({"event": "closed", "result": result}, args.json)
    return 0


def _cmd_review(args: argparse.Namespace) -> int:
    from inv_trend.application.positions.review import review, write_review

    ledger = _ledger(args.ledger)
    marks: dict[tuple[str, str], float] = {}
    if args.marks_from_snapshot:
        marks = _marks_from_snapshot(Path(args.marks_from_snapshot))
    report = review(ledger, marks)
    written = write_review(Path(args.output or "outputs/复盘"), report)
    _print({"report": report, "written_to": str(written)}, args.json)
    return 0


def _cmd_snapshot(args: argparse.Namespace) -> int:
    """账户汇总；``--write`` 时同时把只读快照写盘（webapi / 页面读这份文件）。"""

    from inv_trend.application.positions.export import build_snapshot, write_snapshot
    from inv_trend.application.positions.service import account_snapshot

    ledger = _ledger(args.ledger)
    marks = _marks_from_snapshot(Path(args.marks_from_snapshot)) if args.marks_from_snapshot else {}
    payload = account_snapshot(ledger, marks)
    written = None
    if args.write:
        snapshot = build_snapshot(Path(args.ledger) if args.ledger else DEFAULT_LEDGER, marks)
        written = write_snapshot(Path(args.out or DEFAULT_SNAPSHOT), snapshot)
    output = {"snapshot": payload, "written_to": str(written) if written else None}
    _print(output, args.json)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="inv-trend positions", description="持仓台账：登记 → 成交确认 → 平仓 → 复盘")
    sub = parser.add_subparsers(dest="action", metavar="<action>")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--ledger", default=None, help=f"台账路径（默认 {DEFAULT_LEDGER}）")
    common.add_argument("--json", action="store_true", help="输出 JSON")

    sub.add_parser("list", parents=[common], help="列出未平仓持仓")

    open_parser = sub.add_parser("open", parents=[common], help="登记入场意图")
    open_parser.add_argument("symbol")
    open_parser.add_argument("market")
    open_parser.add_argument("--side", choices=["buy", "sell"], default="buy")
    open_parser.add_argument("--qty", type=float, required=True)
    open_parser.add_argument("--price", type=float, required=True)
    open_parser.add_argument("--stop", type=float, default=None)
    open_parser.add_argument("--ref", default=None)

    fill_parser = sub.add_parser("fill", parents=[common], help="确认成交（支持部分成交 / 拒单）")
    fill_parser.add_argument("symbol")
    fill_parser.add_argument("market")
    fill_parser.add_argument("--fill-id", required=True)
    fill_parser.add_argument("--side", choices=["buy", "sell"], default="buy")
    fill_parser.add_argument("--qty", type=float, required=True)
    fill_parser.add_argument("--price", type=float, required=True)
    fill_parser.add_argument("--fees", type=float, default=0.0)
    fill_parser.add_argument("--filled-at", default=None)
    fill_parser.add_argument("--broker-ref", default=None)
    fill_parser.add_argument("--note", default=None)
    fill_parser.add_argument("--reject", default=None, help="填拒绝原因则记为拒单事件")

    close_parser = sub.add_parser("close", parents=[common], help="全平并写平仓事件")
    close_parser.add_argument("symbol")
    close_parser.add_argument("--price", type=float, required=True)
    close_parser.add_argument("--reason", required=True)
    close_parser.add_argument("--market", default=None, help="同代码多市场持仓时必须显式指定")

    review_parser = sub.add_parser("review", parents=[common], help="生成复盘报告（胜率/持有天数/退出原因）")
    review_parser.add_argument("--marks-from-snapshot", default=None, help="快照目录（取收盘价作为标记价）")
    review_parser.add_argument("--output", default=None, help="复盘输出目录（默认 outputs/复盘）")

    snapshot_parser = sub.add_parser("snapshot", parents=[common], help="账户级汇总（--write 同时导出只读快照）")
    snapshot_parser.add_argument("--marks-from-snapshot", default=None)
    snapshot_parser.add_argument("--write", action="store_true", help="把结果写成 webapi 读取的只读快照")
    snapshot_parser.add_argument("--out", default=None, help=f"快照输出路径（默认 {DEFAULT_SNAPSHOT}）")
    return parser


_ACTIONS = {
    "list": _cmd_list,
    "open": _cmd_open,
    "fill": _cmd_fill,
    "close": _cmd_close,
    "review": _cmd_review,
    "snapshot": _cmd_snapshot,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.action:
        parser.print_help()
        return 2
    try:
        return _ACTIONS[args.action](args)
    except Exception as exc:  # 台账错误要可读，不要抛堆栈给使用者
        print(f"持仓操作失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())