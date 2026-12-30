"""纯逻辑的单轮调度器：新鲜度门禁、指数退避重试、原子心跳与告警去重。

设计约束：
- import 不启动任何线程/定时器；由 CLI ``monitor`` 子命令或
  ``进程监督.ProcessSupervisor`` 周期性调用 :meth:`Scheduler.run_pending`。
- 时钟、墙钟、睡眠、新鲜度探针、通知器、去重器、状态路径全部可注入，
  测试不真实 sleep、不写仓库（默认落 ``outputs/ops/``，测试传 ``tmp_path``）。
- 单次业务异常、通知异常都不会击穿 ``run_pending``：业务失败折算为
  ``RunResult(status="failed")``，通知失败由 ``send_with_retry`` 吞掉。

心跳 JSON 结构（``state_path`` 原子写入）::

    {
      "schema": "inv-trend-scheduler-heartbeat-v1",
      "last_run": "2026-12-27T00:00:00+00:00",
      "last_ok": "2026-12-27T00:00:01+00:00",
      "consecutive_failures": 0,
      "run_count": 1,
      "tasks": {
        "daily_scan": {
          "last_run": "...", "last_ok": "...", "last_status": "ok",
          "attempts": 1, "consecutive_failures": 0,
          "last_error": null, "last_duration_s": 0.012,
          "last_stale_days": null, "last_run_clock": 1234.5
        }
      }
    }
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import os
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from inv_trend.notifications.渠道 import NullNotifier
from inv_trend.notifications.去重与重试 import (
    Deduper,
    atomic_write_json,
    send_with_retry,
)

__all__ = [
    "TaskSpec",
    "RunResult",
    "Scheduler",
    "run_schedule_once",
    "load_task_specs",
    "DEFAULT_OPS_DIR",
    "DEFAULT_HEARTBEAT_PATH",
    "DEFAULT_DEDUP_PATH",
]

DEFAULT_OPS_DIR = Path("outputs/ops")
DEFAULT_HEARTBEAT_PATH = DEFAULT_OPS_DIR / "调度心跳.json"
DEFAULT_DEDUP_PATH = DEFAULT_OPS_DIR / "告警去重.json"
HEARTBEAT_SCHEMA = "inv-trend-scheduler-heartbeat-v1"

# 告警级别：数据过期 = WARNING（门禁拒绝出结论，但不是进程崩溃）；
# 重试耗尽 = CRITICAL（业务连续失败，需要人工介入）。
LEVEL_STALE = "WARNING"
LEVEL_FAILED = "CRITICAL"


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def time_monotonic() -> float:
    return time.monotonic()


def _finite_nonneg(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be a finite nonnegative number")
    return float(value)


@dataclass(frozen=True)
class TaskSpec:
    """一个被调度的业务任务。

    Parameters
    ----------
    name:
        全局唯一任务名，也是心跳/告警指纹的一部分。
    run:
        零参可调用对象；抛异常视为一次失败。
    due_after:
        距上次实际执行的最小间隔（秒）；``0`` 表示每个调度 tick 都到期。
    max_retries:
        首次执行之后的最大重试次数；``0`` 表示不重试。总尝试次数为
        ``max_retries + 1``。
    retry_backoff:
        第 k 次失败后睡眠 ``retry_backoff[min(k, len-1)]`` 秒。
    requires_fresh:
        为 ``True`` 时先过新鲜度门禁，不新鲜则跳过且不调用 ``run``。
    """

    name: str
    run: Callable[[], Any]
    due_after: float
    max_retries: int = 3
    retry_backoff: tuple[float, ...] = (1.0, 2.0, 4.0)
    requires_fresh: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name:
            raise ValueError("task name must be a nonempty string")
        if not callable(self.run):
            raise ValueError(f"task {self.name!r} run must be callable")
        _finite_nonneg(self.due_after, "due_after")
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) \
                or self.max_retries < 0:
            raise ValueError("max_retries must be a nonnegative integer")
        if not self.retry_backoff:
            raise ValueError("retry_backoff must be nonempty")
        for delay in self.retry_backoff:
            _finite_nonneg(delay, "retry_backoff")
        if not isinstance(self.requires_fresh, bool):
            raise ValueError("requires_fresh must be a bool")


@dataclass(frozen=True)
class RunResult:
    """单次任务执行的终态（重试中间态也会以 ``status="retry"`` 追加）。"""

    status: str  # ok | retry | failed | skipped_stale
    attempts: int
    duration_s: float
    error: str | None = None
    task: str = ""
    stale_days: int | None = None


class Scheduler:
    """单轮调度器；``run_pending`` 同步执行所有到期任务并写心跳。

    Parameters
    ----------
    tasks:
        任务规格列表。
    clock:
        单调时钟（秒），用于到期判定与耗时统计；测试可注入假时钟。
    wall_clock:
        返回 UTC ISO 时间字符串的墙钟；用于心跳时间戳。
    state_path:
        心跳 JSON 路径；``None`` 表示只保存在内存（不落盘）。
    notifier:
        实现 ``send(event)`` 的渠道、裸可调用对象，或 ``None``（用
        :class:`NullNotifier`，只记录不发网络请求）。
    freshness_probe:
        零参探针，返回
        ``{"ok": bool, "expected_trading_day": str|None,
           "latest_day": str|None, "stale_days": int|None}``；
        探针自身抛异常按“无法证明新鲜”处理（跳过 + 告警）。
    deduper:
        告警指纹去重器；``None`` 且给了 ``state_path`` 时在同目录自动建
        ``<心跳文件名>_去重.json``。
    sleeper:
        退避睡眠函数；测试注入假 sleeper，不真实等待。
    """

    def __init__(self, tasks: list[TaskSpec], *,
                 clock: Callable[[], float] = time_monotonic,
                 wall_clock: Callable[[], str] = _utc_iso,
                 state_path: str | os.PathLike[str] | None = None,
                 notifier: Any = None,
                 freshness_probe: Callable[[], Mapping[str, Any]] | None = None,
                 deduper: Deduper | None = None,
                 sleeper: Callable[[float], None] = None):
        if not isinstance(tasks, (list, tuple)):
            raise ValueError("tasks must be a list of TaskSpec")
        self.tasks = tuple(tasks)
        names = [spec.name for spec in self.tasks]
        if len(set(names)) != len(names):
            raise ValueError("task names must be unique")
        if not callable(clock):
            raise ValueError("clock must be callable")
        if not callable(wall_clock):
            raise ValueError("wall_clock must be callable")
        if freshness_probe is not None and not callable(freshness_probe):
            raise ValueError("freshness_probe must be callable or None")
        self._clock = clock
        self._wall = wall_clock
        self._sleeper = sleeper or time.sleep
        self.state_path = Path(state_path) if state_path is not None else None
        self.notifier = notifier if notifier is not None else NullNotifier()
        self.freshness_probe = freshness_probe

        if deduper is None and self.state_path is not None:
            dedup_path = self.state_path.with_name(
                f"{self.state_path.stem}_去重.json")
            deduper = Deduper(dedup_path)
        self.deduper = deduper

        self._task_state: dict[str, dict[str, Any]] = {}
        self._clock_last: dict[str, float] = {}
        self._last_run_iso: str | None = None
        self._last_ok_iso: str | None = None
        self._run_count = 0
        self._load_state()

    # ------------------------------------------------------------------ 状态

    def _load_state(self) -> None:
        if self.state_path is None or not self.state_path.exists():
            return
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # 损坏心跳不阻断调度：按首次运行处理，下次写回即覆盖。
            return
        if not isinstance(data, dict):
            return
        self._last_run_iso = data.get("last_run")
        self._last_ok_iso = data.get("last_ok")
        self._run_count = int(data.get("run_count") or 0)
        tasks = data.get("tasks")
        if not isinstance(tasks, dict):
            return
        for name, raw in tasks.items():
            if not isinstance(raw, dict):
                continue
            self._task_state[name] = dict(raw)
            clock_value = raw.get("last_run_clock")
            if isinstance(clock_value, (int, float)) and not isinstance(clock_value, bool):
                self._clock_last[name] = float(clock_value)

    def _global_streak(self) -> int:
        return max(
            (int(t.get("consecutive_failures") or 0) for t in self._task_state.values()),
            default=0,
        )

    def _record(self, spec: TaskSpec, *, status: str, attempts: int,
                error: str | None, duration_s: float, stale_days: int | None,
                now_iso: str, clock_now: float) -> None:
        previous = self._task_state.get(spec.name, {})
        streak = int(previous.get("consecutive_failures") or 0)
        if status == "ok":
            streak = 0
        elif status == "failed":
            streak += 1
        # skipped_stale 是门禁跳过，不计入执行失败连数（但保留独立状态）。
        self._task_state[spec.name] = {
            "last_run": now_iso,
            "last_ok": now_iso if status == "ok" else previous.get("last_ok"),
            "last_status": status,
            "attempts": attempts,
            "consecutive_failures": streak,
            "last_error": error,
            "last_duration_s": round(float(duration_s), 6),
            "last_stale_days": stale_days,
            "last_run_clock": float(clock_now),
        }
        self._clock_last[spec.name] = float(clock_now)

    def _heartbeat_payload(self, now_iso: str) -> dict[str, Any]:
        return {
            "schema": HEARTBEAT_SCHEMA,
            "last_run": now_iso,
            "last_ok": self._last_ok_iso,
            "consecutive_failures": self._global_streak(),
            "run_count": self._run_count,
            "tasks": {name: dict(state) for name, state in self._task_state.items()},
        }

    def _persist(self, now_iso: str) -> None:
        if self.state_path is None:
            return
        atomic_write_json(self.state_path, self._heartbeat_payload(now_iso))

    # ------------------------------------------------------------------ 告警

    def _alert(self, *, severity: str, fingerprint: str, title: str,
               details: Mapping[str, Any], occurred_at: str) -> bool:
        """去重 + 重试发送；返回是否真正送达。任何异常都不向上抛。"""
        if self.deduper is not None and not self.deduper.should_send(fingerprint):
            return False
        event_id = hashlib.sha256(
            f"{fingerprint}|{occurred_at}".encode("utf-8")).hexdigest()
        event = {
            "event_id": event_id,
            "event_type": "SCHEDULER_ALERT",
            "severity": severity,
            "fingerprint": fingerprint,
            "title": title,
            "details": dict(details),
            "occurred_at": occurred_at,
        }
        result = send_with_retry(self.notifier, event, sleeper=self._sleeper)
        if not result.ok and self.deduper is not None:
            # 发送最终失败：释放去重占用，下一 tick 允许再次告警。
            self.deduper.release(fingerprint)
        return result.ok

    # ------------------------------------------------------------------ 执行

    def _due(self, spec: TaskSpec, now: float) -> bool:
        last = self._clock_last.get(spec.name)
        if last is None or now < last:
            # 单调钟在进程重启后不可比（或发生回退），按到期处理。
            return True
        return now - last >= spec.due_after

    def _probe_freshness(self, spec: TaskSpec) -> dict[str, Any]:
        if self.freshness_probe is None:
            return {
                "ok": False,
                "expected_trading_day": None,
                "latest_day": None,
                "stale_days": None,
                "error": "freshness probe unavailable",
            }
        try:
            result = self.freshness_probe()
        except Exception as exc:  # noqa: BLE001 - 探针故障等同无法证明新鲜
            return {
                "ok": False,
                "expected_trading_day": None,
                "latest_day": None,
                "stale_days": None,
                "error": f"freshness probe raised {type(exc).__name__}: {exc}",
            }
        if not isinstance(result, Mapping):
            return {
                "ok": False,
                "expected_trading_day": None,
                "latest_day": None,
                "stale_days": None,
                "error": "freshness probe returned non-mapping",
            }
        stale_days = result.get("stale_days")
        if not isinstance(stale_days, int) or isinstance(stale_days, bool):
            stale_days = None
        return {
            "ok": bool(result.get("ok")),
            "expected_trading_day": result.get("expected_trading_day"),
            "latest_day": result.get("latest_day"),
            "stale_days": stale_days,
            "error": result.get("error"),
        }

    def _run_one(self, spec: TaskSpec, now: float, now_iso: str) -> list[RunResult]:
        started = self._clock()

        if spec.requires_fresh:
            fresh = self._probe_freshness(spec)
            if not fresh["ok"]:
                duration = self._clock() - started
                error = fresh.get("error") or (
                    "data stale: "
                    f"expected={fresh.get('expected_trading_day')!r} "
                    f"latest={fresh.get('latest_day')!r} "
                    f"stale_days={fresh.get('stale_days')!r}"
                )
                self._record(
                    spec, status="skipped_stale", attempts=0, error=error,
                    duration_s=duration, stale_days=fresh["stale_days"],
                    now_iso=now_iso, clock_now=now,
                )
                self._alert(
                    severity=LEVEL_STALE,
                    fingerprint=f"scheduler:stale:{spec.name}",
                    title=f"任务 {spec.name} 数据过期，已跳过执行",
                    details={
                        "task": spec.name,
                        "expected_trading_day": fresh["expected_trading_day"],
                        "latest_day": fresh["latest_day"],
                        "stale_days": fresh["stale_days"],
                        "error": error,
                    },
                    occurred_at=now_iso,
                )
                return [RunResult(
                    "skipped_stale", 0, duration, error, spec.name,
                    fresh["stale_days"])]

        results: list[RunResult] = []
        attempts = 0
        last_error: str | None = None
        for attempt in range(spec.max_retries + 1):
            attempts += 1
            try:
                spec.run()
                duration = self._clock() - started
                self._record(
                    spec, status="ok", attempts=attempts, error=None,
                    duration_s=duration, stale_days=None,
                    now_iso=now_iso, clock_now=now,
                )
                results.append(RunResult("ok", attempts, duration, None, spec.name))
                return results
            except Exception as exc:  # noqa: BLE001 - 业务异常进入重试/失败记账
                last_error = f"{type(exc).__name__}: {exc}"
                elapsed = self._clock() - started
                if attempt < spec.max_retries:
                    delay = spec.retry_backoff[
                        min(attempt, len(spec.retry_backoff) - 1)]
                    results.append(RunResult(
                        "retry", attempts, elapsed, last_error, spec.name))
                    self._sleeper(delay)
                else:
                    duration = self._clock() - started
                    self._record(
                        spec, status="failed", attempts=attempts,
                        error=last_error, duration_s=duration, stale_days=None,
                        now_iso=now_iso, clock_now=now,
                    )
                    self._alert(
                        severity=LEVEL_FAILED,
                        fingerprint=f"scheduler:failed:{spec.name}",
                        title=f"任务 {spec.name} 重试耗尽，已标记失败",
                        details={
                            "task": spec.name,
                            "attempts": attempts,
                            "max_retries": spec.max_retries,
                            "error": last_error,
                        },
                        occurred_at=now_iso,
                    )
                    results.append(RunResult(
                        "failed", attempts, duration, last_error, spec.name))
                    return results
        return results  # pragma: no cover - 循环内必然 return

    def run_pending(self, now: float | None = None) -> list[RunResult]:
        """执行所有到期任务；无论是否有到期任务都刷新心跳。"""
        current = self._clock() if now is None else now
        now_iso = self._wall()
        results: list[RunResult] = []
        any_ok = False
        for spec in self.tasks:
            if not self._due(spec, current):
                continue
            task_results = self._run_one(spec, current, now_iso)
            results.extend(task_results)
            if any(r.status == "ok" for r in task_results):
                any_ok = True

        self._run_count += 1
        self._last_run_iso = now_iso
        if any_ok:
            self._last_ok_iso = now_iso
        self._persist(now_iso)
        return results

    # ------------------------------------------------------------------ 健康

    def health(self) -> dict[str, Any]:
        """读回心跳（文件优先），返回可 JSON 序列化的健康摘要。

        连续失败（顶层或任一任务）>= 3 判 ``healthy=False``；
        从未写过心跳时返回 ``healthy=False, reason="no_heartbeat"``。
        """
        data: dict[str, Any] | None = None
        if self.state_path is not None and self.state_path.exists():
            try:
                loaded = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except (OSError, ValueError):
                data = None
        if data is None:
            data = self._heartbeat_payload(self._wall()) if self._task_state \
                or self._last_run_iso else None

        if data is None:
            return {
                "healthy": False,
                "reason": "no_heartbeat",
                "last_run": None,
                "last_ok": None,
                "consecutive_failures": 0,
                "run_count": 0,
                "tasks": {},
            }

        raw_tasks = data.get("tasks")
        tasks = raw_tasks if isinstance(raw_tasks, dict) else {}
        task_summary: dict[str, dict[str, Any]] = {}
        max_task_streak = 0
        for name, raw in tasks.items():
            if not isinstance(raw, dict):
                continue
            streak = int(raw.get("consecutive_failures") or 0)
            max_task_streak = max(max_task_streak, streak)
            task_summary[name] = {
                "last_run": raw.get("last_run"),
                "last_ok": raw.get("last_ok"),
                "last_status": raw.get("last_status"),
                "attempts": raw.get("attempts"),
                "consecutive_failures": streak,
                "last_error": raw.get("last_error"),
                "last_stale_days": raw.get("last_stale_days"),
            }

        global_streak = int(data.get("consecutive_failures") or 0)
        effective = max(global_streak, max_task_streak)
        unhealthy = effective >= 3
        return {
            "healthy": not unhealthy,
            "reason": "consecutive_failures>=3" if unhealthy else "ok",
            "last_run": data.get("last_run"),
            "last_ok": data.get("last_ok"),
            "consecutive_failures": effective,
            "run_count": int(data.get("run_count") or 0),
            "tasks": task_summary,
        }


# ---------------------------------------------------------------------- 配置

def _resolve_ref(ref: str) -> Callable[..., Any]:
    """解析 ``"包.模块:函数"`` 形式的可调用引用。"""
    if not isinstance(ref, str) or ":" not in ref:
        raise ValueError(f"invalid callable reference: {ref!r}")
    module_name, _, attr = ref.partition(":")
    if not module_name or not attr:
        raise ValueError(f"invalid callable reference: {ref!r}")
    module = importlib.import_module(module_name)
    try:
        obj = getattr(module, attr)
    except AttributeError as exc:
        raise ValueError(f"callable not found: {ref!r}") from exc
    if not callable(obj):
        raise ValueError(f"reference is not callable: {ref!r}")
    return obj


def load_task_specs(config_path: str | os.PathLike[str]
                    ) -> tuple[list[TaskSpec], Callable[[], Mapping[str, Any]] | None]:
    """从 YAML/JSON 配置加载任务；``run_ref`` 为 ``模块:函数`` 字符串。

    配置形态::

        freshness_probe_ref: "inv_trend.monitoring.新鲜度探针:build_probe"
        tasks:
          - name: daily_scan
            run_ref: "inv_trend.cli.xxx:run"
            due_after: 300
            max_retries: 2
            retry_backoff: [1, 2, 4]
            requires_fresh: true
    """
    path = Path(config_path)
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in {".yaml", ".yml"}:
        import yaml
        raw = yaml.safe_load(text)
    else:
        raw = json.loads(text)
    if not isinstance(raw, dict):
        raise ValueError("scheduler config must be a mapping")

    specs: list[TaskSpec] = []
    for item in raw.get("tasks") or []:
        if not isinstance(item, dict):
            raise ValueError("each task config must be a mapping")
        run = item.get("run")
        if run is None and item.get("run_ref"):
            run = _resolve_ref(item["run_ref"])
        if not callable(run):
            raise ValueError(f"task {item.get('name')!r} requires run or run_ref")
        kwargs: dict[str, Any] = {
            "name": item["name"],
            "run": run,
            "due_after": item.get("due_after", 0),
        }
        if item.get("max_retries") is not None:
            kwargs["max_retries"] = item["max_retries"]
        if item.get("retry_backoff") is not None:
            kwargs["retry_backoff"] = tuple(item["retry_backoff"])
        if item.get("requires_fresh") is not None:
            kwargs["requires_fresh"] = item["requires_fresh"]
        specs.append(TaskSpec(**kwargs))

    probe_ref = raw.get("freshness_probe_ref")
    probe = _resolve_ref(probe_ref) if probe_ref else None
    return specs, probe


def run_schedule_once(config_path: str | os.PathLike[str] | None = None,
                      state_path: str | os.PathLike[str] | None = None, *,
                      tasks: list[TaskSpec] | None = None,
                      freshness_probe: Callable[[], Mapping[str, Any]] | None = None,
                      notifier: Any = None,
                      deduper: Deduper | None = None,
                      clock: Callable[[], float] = time_monotonic,
                      wall_clock: Callable[[], str] = _utc_iso,
                      sleeper: Callable[[float], None] = None,
                      dedup_state_path: str | os.PathLike[str] | None = None
                      ) -> dict[str, Any]:
    """CLI/进程监督可直接调用的单轮入口（纯函数化：所有 IO 路径可注入）。

    Returns
    -------
    dict
        ``status``（ok/stale/failed）、``results``（RunResult 字典列表）、
        ``health``（健康摘要）、``state_path``（心跳文件路径）。
    """
    if tasks is None:
        if config_path is None:
            raise ValueError("run_schedule_once requires config_path or tasks")
        tasks, config_probe = load_task_specs(config_path)
        if freshness_probe is None:
            freshness_probe = config_probe

    heartbeat_path = Path(state_path) if state_path is not None \
        else DEFAULT_HEARTBEAT_PATH
    if deduper is None:
        dedup_path = Path(dedup_state_path) if dedup_state_path is not None \
            else DEFAULT_DEDUP_PATH
        deduper = Deduper(dedup_path)

    scheduler = Scheduler(
        tasks,
        clock=clock,
        wall_clock=wall_clock,
        state_path=heartbeat_path,
        notifier=notifier,
        freshness_probe=freshness_probe,
        deduper=deduper,
        sleeper=sleeper,
    )
    results = scheduler.run_pending()
    health = scheduler.health()

    if any(r.status == "failed" for r in results):
        status = "failed"
    elif any(r.status == "skipped_stale" for r in results):
        status = "stale"
    else:
        status = "ok"

    return {
        "status": status,
        "results": [asdict(r) for r in results],
        "health": health,
        "state_path": str(heartbeat_path),
    }
