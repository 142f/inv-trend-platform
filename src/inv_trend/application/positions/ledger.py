"""追加式 JSONL 持仓台账。

事件只追加、不原地修改；所有持仓数字均由事件流 replay 得到。写入采用
“同目录临时文件 + fsync + os.replace”，避免主台账停留在半行 JSON。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Iterable

__all__ = ["Fill", "LedgerError", "Position", "PositionLedger"]


class LedgerError(ValueError):
    """台账结构、成交校验或事件回放失败。"""

    def __init__(
        self,
        message: str,
        *,
        line_number: int | None = None,
        path: str | Path | None = None,
    ) -> None:
        super().__init__(message)
        self.line_number = line_number
        self.path = Path(path) if path is not None else None


@dataclass(frozen=True)
class Fill:
    fill_id: str
    symbol: str
    market: str
    side: str = "buy"
    qty: float = 0.0
    price: float = 0.0
    fees: float = 0.0
    filled_at: datetime | str | None = None
    broker_ref: str | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        if not self.fill_id or not self.symbol or not self.market:
            raise ValueError("fill_id/symbol/market are required")
        if self.side not in {"buy", "sell"}:
            raise ValueError("side must be buy or sell")
        if self.qty < 0 or self.price < 0 or self.fees < 0:
            raise ValueError("qty/price/fees must be nonnegative")


@dataclass(frozen=True)
class Position:
    symbol: str
    market: str
    qty: float
    avg_price: float
    opened_at: datetime
    fees_paid: float
    realized_pnl: float
    direction: int


def _parse_datetime(value: datetime | str | None, *, field: str = "filled_at") -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise LedgerError(f"{field} 不是合法 ISO 时间: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


def _key(symbol: str, market: str) -> tuple[str, str]:
    return symbol.upper(), market.upper()


class PositionMap(dict):
    """支持 ``(symbol, market)`` 与唯一 ``symbol`` 两种读取方式的持仓映射。"""

    def __getitem__(self, key: str | tuple[str, str]) -> Position:
        if isinstance(key, tuple):
            return super().__getitem__(_key(key[0], key[1]))
        matches = [
            (composite_key, position)
            for composite_key, position in self.items()
            if composite_key[0] == str(key).upper()
        ]
        if not matches:
            raise KeyError(key)
        if len(matches) > 1:
            raise KeyError(f"symbol {key} has multiple markets; use (symbol, market)")
        return matches[0][1]

    def get(self, key: str | tuple[str, str], default: Position | None = None):
        try:
            return self[key]
        except KeyError:
            return default


def _number(value: Any, field: str, *, nonnegative: bool = True) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise LedgerError(f"{field} 必须是数字") from exc
    if result != result or result in (float("inf"), float("-inf")):
        raise LedgerError(f"{field} 必须是有限数字")
    if nonnegative and result < 0:
        raise LedgerError(f"{field} 不能为负数")
    return result


class PositionLedger:
    """JSONL 事件台账。

    每个事件一行；``replay()`` 不依赖内存中的持仓缓存，因此进程重启后仍可恢复。
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._events: list[dict[str, Any]] = []
        self._fill_events: dict[str, dict[str, Any]] = {}
        self._active_refs: dict[tuple[str, str], str] = {}
        self._load()

    @property
    def events(self) -> list[dict[str, Any]]:
        return [dict(event) for event in self._events]

    def position_ref_for(self, symbol: str, market: str) -> str | None:
        return self._active_refs.get(_key(symbol, market))

    def _load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as handle:
            for line_number, raw_line in enumerate(handle, start=1):
                if not raw_line.strip():
                    continue
                try:
                    event = json.loads(raw_line)
                except json.JSONDecodeError as exc:
                    raise LedgerError(
                        f"台账第 {line_number} 行不是合法 JSON: {exc.msg}",
                        line_number=line_number,
                        path=self.path,
                    ) from exc
                if not isinstance(event, dict) or not event.get("type"):
                    raise LedgerError(
                        f"台账第 {line_number} 行缺少事件类型",
                        line_number=line_number,
                        path=self.path,
                    )
                self._index_event(event)
                self._events.append(event)

    def _index_event(self, event: dict[str, Any]) -> None:
        event_type = event.get("type")
        symbol = event.get("symbol")
        market = event.get("market")
        if not event_type or not symbol or not market:
            return
        key = _key(str(symbol), str(market))
        if event_type == "intent":
            ref = event.get("position_ref") or event.get("ref")
            if ref:
                self._active_refs[key] = str(ref)
        elif event_type == "fill":
            fill_id = event.get("fill_id")
            if fill_id:
                self._fill_events[str(fill_id)] = event
            ref = event.get("position_ref")
            if ref:
                self._active_refs[key] = str(ref)
        elif event_type == "closed":
            self._active_refs.pop(key, None)

    def _write_atomic(self, events: Iterable[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            dir=self.path.parent,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                for event in events:
                    handle.write(
                        json.dumps(
                            event,
                            ensure_ascii=False,
                            separators=(",", ":"),
                            allow_nan=False,
                        )
                    )
                    handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, self.path)
        except BaseException:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def _append(self, event: dict[str, Any]) -> None:
        candidate = [*self._events, event]
        self._write_atomic(candidate)
        self._events = candidate
        self._index_event(event)

    def open_from_signal(
        self,
        symbol: str,
        market: str,
        side: str,
        qty: float,
        price: float,
        stop: float | None,
        ref: str,
        *,
        created_at: datetime | str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """登记待执行入场意图；此方法不代表已经成交。"""
        if not symbol or not market or not ref:
            raise LedgerError("symbol/market/ref are required")
        if side not in {"buy", "sell"}:
            raise LedgerError("side must be buy or sell")
        qty = _number(qty, "qty")
        price = _number(price, "price")
        if qty <= 0:
            raise LedgerError("intent qty must be positive")
        if stop is not None:
            stop = _number(stop, "stop")
            if stop <= 0:
                raise LedgerError("stop must be positive")
        created = _parse_datetime(created_at, field="created_at")
        event = {
            "type": "intent",
            "symbol": symbol.upper(),
            "market": market.upper(),
            "side": side,
            "qty": qty,
            "price": price,
            "stop": stop,
            "ref": ref,
            "position_ref": ref,
            "created_at": _iso(created),
            "note": note,
        }
        self._append(event)
        return dict(event)

    def confirm_fill(
        self,
        fill: Fill,
        *,
        status: str = "filled",
        reason: str | None = None,
        position_ref: str | None = None,
        rejected_at: datetime | str | None = None,
    ) -> Fill | dict[str, Any] | None:
        """确认成交；``status='rejected'`` 时写拒单事件且不改变持仓。"""
        if status == "rejected":
            return self.reject(
                fill.symbol,
                fill.market,
                fill_id=fill.fill_id,
                broker_ref=fill.broker_ref,
                reason=reason or "rejected",
                rejected_at=rejected_at or fill.filled_at,
                qty=fill.qty,
                price=fill.price,
                side=fill.side,
                position_ref=position_ref,
            )
        if status != "filled":
            raise LedgerError(f"unsupported fill status: {status}")

        if fill.fill_id in self._fill_events:
            existing = self._fill_events[fill.fill_id]
            candidate = self._fill_event_from_dataclass(fill, existing.get("position_ref"))
            if json.dumps(existing, sort_keys=True, ensure_ascii=False) != json.dumps(
                candidate, sort_keys=True, ensure_ascii=False
            ):
                raise LedgerError(
                    f"重复 fill_id={fill.fill_id} 的成交内容不一致",
                    path=self.path,
                )
            return fill

        qty = _number(fill.qty, "qty")
        price = _number(fill.price, "price")
        fees = _number(fill.fees, "fees")
        if qty <= 0:
            raise LedgerError("filled qty must be positive")
        filled_at = _parse_datetime(fill.filled_at)
        key = _key(fill.symbol, fill.market)
        ref = position_ref or self._active_refs.get(key) or fill.broker_ref
        if ref is None:
            ref = f"{fill.symbol.upper()}:{fill.market.upper()}:{fill.fill_id}"

        event = {
            "type": "fill",
            "fill_id": fill.fill_id,
            "symbol": fill.symbol.upper(),
            "market": fill.market.upper(),
            "side": fill.side,
            "qty": qty,
            "price": price,
            "fees": fees,
            "filled_at": _iso(filled_at),
            "broker_ref": fill.broker_ref,
            "note": fill.note,
            "position_ref": ref,
        }
        # 先做回放校验，避免超卖事件落盘后才发现。
        positions = self.replay()
        self._validate_fill(positions.get(key), event)
        self._append(event)
        return fill

    def reject(
        self,
        symbol: str,
        market: str,
        *,
        fill_id: str | None = None,
        broker_ref: str | None = None,
        reason: str = "rejected",
        rejected_at: datetime | str | None = None,
        qty: float | None = None,
        price: float | None = None,
        side: str | None = None,
        position_ref: str | None = None,
    ) -> dict[str, Any]:
        if not symbol or not market:
            raise LedgerError("symbol/market are required")
        if not reason:
            raise LedgerError("rejection reason is required")
        if side is not None and side not in {"buy", "sell"}:
            raise LedgerError("side must be buy or sell")
        event = {
            "type": "rejected",
            "symbol": symbol.upper(),
            "market": market.upper(),
            "fill_id": fill_id,
            "broker_ref": broker_ref,
            "side": side,
            "qty": _number(qty, "qty") if qty is not None else None,
            "price": _number(price, "price") if price is not None else None,
            "reason": reason,
            "rejected_at": _iso(_parse_datetime(rejected_at, field="rejected_at")),
            "position_ref": position_ref or self._active_refs.get(_key(symbol, market)),
        }
        self._append(event)
        return dict(event)

    def reject_fill(
        self,
        fill: Fill,
        *,
        reason: str = "rejected",
        position_ref: str | None = None,
        rejected_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        """``confirm_fill(..., status="rejected")`` 的语义化别名。"""
        result = self.confirm_fill(
            fill,
            status="rejected",
            reason=reason,
            position_ref=position_ref,
            rejected_at=rejected_at,
        )
        assert isinstance(result, dict)
        return result

    def record_rejection(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """``reject`` 的语义化别名。"""
        return self.reject(*args, **kwargs)

    def record_stop_breach(
        self,
        symbol: str,
        market: str,
        price: float,
        *,
        at: datetime | str | None = None,
        position_ref: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """登记止损曾经被触发/击穿；复盘可据此标记 stop_breached。"""
        event = {
            "type": "stop_breach",
            "symbol": symbol.upper(),
            "market": market.upper(),
            "price": _number(price, "price"),
            "at": _iso(_parse_datetime(at, field="at")),
            "position_ref": position_ref or self._active_refs.get(_key(symbol, market)),
            "note": note,
        }
        self._append(event)
        return dict(event)

    def close(
        self,
        symbol: str,
        price: float,
        reason: str,
        *,
        market: str | None = None,
        fees: float = 0.0,
        closed_at: datetime | str | None = None,
        position_ref: str | None = None,
        stop_breached: bool | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """全平当前持仓并追加 ``closed`` 事件。"""
        if not reason:
            raise LedgerError("close reason is required")
        price = _number(price, "price")
        fees = _number(fees, "fees")
        closed_dt = _parse_datetime(closed_at, field="closed_at")
        positions = self.replay()
        if market is not None:
            key = _key(symbol, market)
            position = positions.get(key)
        else:
            matches = [
                (composite_key, candidate)
                for composite_key, candidate in positions.items()
                if composite_key[0] == symbol.upper()
            ]
            if len(matches) > 1:
                raise LedgerError(
                    f"{symbol} 存在多个市场持仓，close 必须显式指定 market"
                )
            key, position = matches[0] if matches else (None, None)
        if position is None or position.qty <= 0:
            raise LedgerError(f"{symbol} {market or ''} 当前没有可平仓持仓")
        ref = position_ref or self._active_refs.get(key)
        if ref is None:
            raise LedgerError(f"{symbol} {market} 缺少 position_ref")

        realized_pnl = (
            position.direction
            * position.qty
            * (price - position.avg_price)
            - fees
        )
        holding_days = (closed_dt - position.opened_at).total_seconds() / 86400.0
        if holding_days < 0:
            raise LedgerError("closed_at 早于 opened_at")

        if stop_breached is None:
            stop_breached = self._infer_stop_breach(
                key=key,
                ref=ref,
                reason=reason,
                opened_at=position.opened_at,
            )

        event = {
            "type": "closed",
            "symbol": position.symbol,
            "market": position.market,
            "position_ref": ref,
            "qty": position.qty,
            "price": price,
            "avg_price": position.avg_price,
            "fees": fees,
            "total_fees_paid": position.fees_paid + fees,
            "opened_at": _iso(position.opened_at),
            "closed_at": _iso(closed_dt),
            "holding_days": holding_days,
            "realized_pnl": realized_pnl,
            "reason": reason,
            "exit_reason": reason,
            "stop_breached": bool(stop_breached),
            "note": note,
        }
        self._append(event)
        return dict(event)

    def replay(self) -> PositionMap:
        """从全部事件重算当前持仓；已平仓仓位不会留在返回值中。"""
        positions = PositionMap()
        for event in self._events:
            event_type = event["type"]
            if event_type == "fill":
                key = _key(event["symbol"], event["market"])
                self._apply_fill(positions, key, event)
            elif event_type == "closed":
                key = _key(event["symbol"], event["market"])
                self._apply_closed(positions, key, event)
        return positions

    @staticmethod
    def _validate_fill(
        position: Position | None,
        event: dict[str, Any],
    ) -> None:
        if position is None:
            return
        side = event["side"]
        reducing = (
            (position.direction == 1 and side == "sell")
            or (position.direction == -1 and side == "buy")
        )
        if reducing and event["qty"] > position.qty + 1e-12:
            raise LedgerError(
                f"超卖/超买平仓被拒绝: {event['symbol']} {event['market']} "
                f"qty={event['qty']} > position_qty={position.qty}",
                path=None,
            )

    def _apply_fill(
        self,
        positions: dict[tuple[str, str], Position],
        key: tuple[str, str],
        event: dict[str, Any],
    ) -> None:
        qty = float(event["qty"])
        price = float(event["price"])
        fees = float(event.get("fees", 0.0))
        filled_at = _parse_datetime(event.get("filled_at"))
        current = positions.get(key)

        if current is None:
            direction = 1 if event["side"] == "buy" else -1
            avg_price = (qty * price + fees) / qty
            positions[key] = Position(
                symbol=event["symbol"],
                market=event["market"],
                qty=qty,
                avg_price=avg_price,
                opened_at=filled_at,
                fees_paid=fees,
                realized_pnl=0.0,
                direction=direction,
            )
            return

        reducing = (
            (current.direction == 1 and event["side"] == "sell")
            or (current.direction == -1 and event["side"] == "buy")
        )
        if reducing:
            if qty > current.qty + 1e-12:
                raise LedgerError(
                    f"超卖/超买平仓被拒绝: {event['symbol']} {event['market']}"
                )
            realized_pnl = (
                current.realized_pnl
                + current.direction * qty * (price - current.avg_price)
                - fees
            )
            remaining = current.qty - qty
            if remaining <= 1e-12:
                positions.pop(key, None)
                return
            positions[key] = Position(
                symbol=current.symbol,
                market=current.market,
                qty=remaining,
                avg_price=current.avg_price,
                opened_at=current.opened_at,
                fees_paid=current.fees_paid + fees,
                realized_pnl=realized_pnl,
                direction=current.direction,
            )
            return

        total_qty = current.qty + qty
        avg_price = (
            current.qty * current.avg_price
            + qty * price
            + fees
        ) / total_qty
        positions[key] = Position(
            symbol=current.symbol,
            market=current.market,
            qty=total_qty,
            avg_price=avg_price,
            opened_at=current.opened_at,
            fees_paid=current.fees_paid + fees,
            realized_pnl=current.realized_pnl,
            direction=current.direction,
        )

    def _apply_closed(
        self,
        positions: dict[tuple[str, str], Position],
        key: tuple[str, str],
        event: dict[str, Any],
    ) -> None:
        current = positions.get(key)
        if current is None:
            raise LedgerError(
                f"closed 事件找不到持仓: {event.get('symbol')} {event.get('market')}"
            )
        closed_qty = float(event["qty"])
        if abs(closed_qty - current.qty) > 1e-9:
            raise LedgerError(
                f"closed 数量与当前持仓不一致: {closed_qty} != {current.qty}"
            )
        positions.pop(key, None)

    def _infer_stop_breach(
        self,
        *,
        key: tuple[str, str],
        ref: str,
        reason: str,
        opened_at: datetime,
    ) -> bool:
        normalized_reason = str(reason).upper().replace("-", "_").replace(" ", "_")
        if normalized_reason in {"STOP_EXIT", "STOP_LOSS", "STOP", "STOP_TRIGGERED"}:
            return True
        for event in self._events:
            if event.get("type") != "stop_breach":
                continue
            if _key(event["symbol"], event["market"]) != key:
                continue
            if event.get("position_ref") not in {None, ref}:
                continue
            event_at = _parse_datetime(event.get("at"))
            if event_at >= opened_at:
                return True
        return False

    @staticmethod
    def _fill_event_from_dataclass(
        fill: Fill,
        position_ref: str | None,
    ) -> dict[str, Any]:
        return {
            "type": "fill",
            "fill_id": fill.fill_id,
            "symbol": fill.symbol.upper(),
            "market": fill.market.upper(),
            "side": fill.side,
            "qty": float(fill.qty),
            "price": float(fill.price),
            "fees": float(fill.fees),
            "filled_at": _iso(_parse_datetime(fill.filled_at)),
            "broker_ref": fill.broker_ref,
            "note": fill.note,
            "position_ref": position_ref,
        }
