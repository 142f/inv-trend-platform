"""快照读取层：文件即真源，带 mtime 有界缓存，缺失即报错而不编造。"""

from __future__ import annotations

from collections import OrderedDict
import json
import threading
from pathlib import Path
from typing import Any


class SnapshotMissing(RuntimeError):
    """快照目录、文件缺失或内容不可读。"""


class SnapshotStore:
    """线程安全的只读快照仓储。"""

    def __init__(self, root: Path, *, max_cache_entries: int = 512) -> None:
        self._root = Path(root)
        self._lock = threading.Lock()
        self._max_cache_entries = max(1, int(max_cache_entries))
        self._cache: OrderedDict[Path, tuple[float, Any]] = OrderedDict()

    @property
    def root(self) -> Path:
        return self._root

    def _read(self, path: Path) -> Any:
        with self._lock:
            cached = self._cache.get(path)
            if cached is not None:
                mtime, payload = cached
                if path.exists() and path.stat().st_mtime == mtime:
                    self._cache.move_to_end(path)
                    return payload
        if not path.is_file():
            raise SnapshotMissing(f"快照文件缺失: {path.name}")
        try:
            file_mtime = path.stat().st_mtime
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise SnapshotMissing(f"快照文件不可读: {path.name}") from exc
        with self._lock:
            self._cache[path] = (file_mtime, payload)
            self._cache.move_to_end(path)
            while len(self._cache) > self._max_cache_entries:
                self._cache.popitem(last=False)
        return payload

    def meta(self) -> dict:
        return self._read(self._root / "meta.json")

    def quotes(self) -> dict:
        return self._read(self._root / "quotes.json")

    def quote_rows(self) -> list[dict]:
        return list(self.quotes().get("rows") or [])

    def indices(self) -> list[dict]:
        path = self._root / "indices.json"
        if not path.is_file():
            return []
        return list(self._read(path).get("rows") or [])

    def kline(self, market: str, symbol: str) -> dict:
        safe_market = _safe(market)
        safe_symbol = _safe(symbol)
        kline_root = (self._root / "kline").resolve()
        path = (kline_root / safe_market / f"{safe_symbol}.json").resolve()
        try:
            path.relative_to(kline_root)
        except ValueError as exc:
            raise SnapshotMissing(f"非法路径: {market!r}/{symbol!r}") from exc
        return self._read(path)

    def validation(self) -> dict:
        path = self._root / "validation.json"
        return self._read(path) if path.is_file() else {}

    def exists(self) -> bool:
        return (self._root / "meta.json").is_file()


def _safe(token: str) -> str:
    raw = str(token)
    cleaned = "".join(ch for ch in raw if ch.isalnum() or ch in {"-", "_", "."})
    if not cleaned or cleaned != raw or raw in {".", ".."} or ".." in raw:
        raise SnapshotMissing(f"非法代码: {token!r}")
    return cleaned
