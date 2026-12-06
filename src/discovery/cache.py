"""Small in-memory TTL cache shared by the discovery clients.

Bounded (oldest entry evicted first) and safe to use from many asyncio tasks:
every operation is synchronous, and a threading lock also guards it in case a
worker thread (asyncio.to_thread) ever touches it.

Usage:
    hit = cache.get(key)
    if hit is not MISS:
        return hit
    value = await fetch()
    cache.set(key, value, ttl=NEGATIVE_TTL if value is None else POSITIVE_TTL)
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Callable, Hashable

POSITIVE_TTL = 24 * 3600.0  # found something: keep for a day
NEGATIVE_TTL = 3600.0  # "not found": keep for an hour

MISS: Any = object()  # sentinel: distinguishes "not cached" from a cached None


class TTLCache:
    def __init__(
        self,
        max_entries: int = 5_000,
        default_ttl: float = POSITIVE_TTL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries = max_entries
        self.default_ttl = default_ttl
        self._clock = clock
        self._data: OrderedDict[Hashable, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Hashable) -> Any:
        """Return the cached value, or MISS if absent or expired."""
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return MISS
            expires_at, value = entry
            if self._clock() >= expires_at:
                del self._data[key]
                return MISS
            return value

    def set(self, key: Hashable, value: Any, ttl: float | None = None) -> None:
        ttl = self.default_ttl if ttl is None else ttl
        with self._lock:
            # Re-setting a key moves it to the newest position.
            self._data.pop(key, None)
            self._data[key] = (self._clock() + ttl, value)
            while len(self._data) > self.max_entries:
                self._data.popitem(last=False)  # evict the oldest insert

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        return len(self._data)
