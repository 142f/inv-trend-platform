"""告警指纹去重与有界重试；运维路径不因通知失败而向上抛异常。

设计口径：
- ``Deduper`` 以 ``fingerprint -> 最近一次发送的 epoch 秒`` 持久化，窗口内
  同一指纹只允许发送一次；状态文件原子替换（``os.replace``）。
- ``send_with_retry`` 同时兼容 ``NotificationChannel`` 风格对象（实现
  ``send(event)``）与裸可调用对象；任何发送异常都被捕获并折算为
  ``SendResult(ok=False, ...)``，绝不向调度器上层抛出。
- 所有时间与睡眠均可注入（测试用假时钟 / 假 sleeper），import 时不启动线程。
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable, Mapping

__all__ = ["Deduper", "SendResult", "send_with_retry", "atomic_write_json"]


def atomic_write_json(path: str | os.PathLike[str], payload: Mapping[str, Any]) -> None:
    """同目录临时文件 + ``os.replace`` 原子落盘；父目录自动创建。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.tmp{os.getpid()}")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, sort_keys=True, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, target)


@dataclass(frozen=True)
class SendResult:
    """一次（含重试）发送的最终结果；失败也不抛异常。"""

    ok: bool
    attempts: int
    error: str | None = None
    receipt: Any = None


class Deduper:
    """窗口内指纹去重；状态可跨进程重启保留。

    Parameters
    ----------
    state_path:
        去重状态 JSON 路径；``None`` 表示纯内存（不落盘）。
    window_s:
        同一指纹的最小重发间隔（秒），默认 900（15 分钟）。
    """

    def __init__(self, state_path: str | os.PathLike[str] | None = None, *,
                 window_s: float = 900.0):
        if isinstance(window_s, bool) or not isinstance(window_s, (int, float)) \
                or not math.isfinite(window_s) or window_s <= 0:
            raise ValueError("window_s must be a finite positive number")
        self.window_s = float(window_s)
        self.state_path = Path(state_path) if state_path is not None else None
        self._lock = threading.Lock()
        self._fingerprints: dict[str, float] = {}
        self._load()

    def _load(self) -> None:
        if self.state_path is None or not self.state_path.exists():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # 损坏的去重状态不应阻断告警链路：按空状态重新开始。
            self._fingerprints = {}
            return
        fps = raw.get("fingerprints") if isinstance(raw, dict) else None
        if isinstance(fps, dict):
            self._fingerprints = {
                str(k): float(v) for k, v in fps.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }

    def _persist_locked(self) -> None:
        if self.state_path is None:
            return
        atomic_write_json(self.state_path, {
            "schema": "inv-trend-dedup-v1",
            "window_s": self.window_s,
            "fingerprints": self._fingerprints,
        })

    def should_send(self, fingerprint: str, now: float | None = None) -> bool:
        """窗口内首次出现返回 ``True`` 并记录发送时间；否则 ``False``。"""
        if not isinstance(fingerprint, str) or not fingerprint:
            raise ValueError("fingerprint must be a nonempty string")
        current = time.time() if now is None else now
        if isinstance(current, bool) or not isinstance(current, (int, float)) \
                or not math.isfinite(current):
            raise ValueError("now must be a finite epoch second")
        with self._lock:
            last = self._fingerprints.get(fingerprint)
            if last is not None and current - last < self.window_s:
                return False
            self._fingerprints[fingerprint] = float(current)
            self._persist_locked()
            return True

    def release(self, fingerprint: str) -> None:
        """回滚占用：发送最终失败时调用，允许下一 tick 立即重试该指纹。"""
        with self._lock:
            if self._fingerprints.pop(fingerprint, None) is not None:
                self._persist_locked()

    def reset(self) -> None:
        """清空全部指纹并持久化（保留状态文件本身）。"""
        with self._lock:
            self._fingerprints = {}
            self._persist_locked()

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            return dict(self._fingerprints)


def _event_id_for(message: Any) -> str:
    if isinstance(message, Mapping):
        existing = message.get("event_id")
        if isinstance(existing, str) and len(existing) == 64:
            return existing
        material = json.dumps(message, ensure_ascii=False, sort_keys=True, default=str)
    else:
        material = str(message)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def send_with_retry(notifier: Any, message: Any, *,
                    attempts: int = 3,
                    backoff: tuple[float, ...] = (0.1, 0.2),
                    sleeper: Callable[[float], None] = time.sleep) -> SendResult:
    """有界重试发送；全部失败也只返回 ``SendResult(ok=False)``，不抛异常。

    ``notifier`` 支持：
    - 实现 ``send(event)`` 的渠道对象（如 ``WebhookNotifier`` / ``NullNotifier``）；
    - 裸可调用对象，直接接收 ``message``。

    ``message`` 为字符串时包装成最小事件信封；为映射且缺少合法
    ``event_id`` 时补一个 SHA-256 标识，以满足 ``WebhookNotifier`` 的校验。
    """
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
        raise ValueError("attempts must be a positive integer")
    if not backoff or any(
            isinstance(d, bool) or not isinstance(d, (int, float))
            or not math.isfinite(d) or d < 0 for d in backoff):
        raise ValueError("backoff must be a nonempty tuple of nonnegative numbers")

    if notifier is None:
        return SendResult(ok=False, attempts=0, error="notifier is None")

    if callable(notifier) and not hasattr(notifier, "send"):
        sender = notifier
        payload: Any = message
    else:
        send_method = getattr(notifier, "send", None)
        if not callable(send_method):
            return SendResult(ok=False, attempts=0,
                             error="notifier has no callable send(event)")
        if isinstance(message, Mapping):
            payload = dict(message)
            payload.setdefault("event_id", _event_id_for(payload))
        else:
            payload = {"event_id": _event_id_for(message), "message": message}
        sender = send_method

    last_error: str | None = None
    for attempt in range(attempts):
        try:
            receipt = sender(payload)
            return SendResult(ok=True, attempts=attempt + 1, receipt=receipt)
        except Exception as exc:  # noqa: BLE001 - 运维路径必须吞掉渠道异常
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < attempts - 1:
                sleeper(float(backoff[min(attempt, len(backoff) - 1)]))
    return SendResult(ok=False, attempts=attempts, error=last_error)
