"""Async single-flight TTL cache preventing concurrent cache stampedes.

Guarantees:
- At most one upstream loader runs concurrently per cache key (single-flight coalescing).
- Monotonic TTL clock (injectable for zero-sleep deterministic tests).
- Bounded entry count (evicts expired/oldest entries).
- Waiter cancellation does NOT abort a shared fetch while other waiters remain; if all
  waiters cancel, the shared task cancels cleanly and removes its in-flight slot.
- Errors NEVER poison the in-flight slot (slot is always cleared in ``finally``).
- Optional ``stale_on_error`` returns last known value if refresh fails.
"""

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Awaitable, Callable, Generic, Optional, TypeVar

K = TypeVar("K")
V = TypeVar("V")


@dataclass
class _CacheEntry(Generic[V]):
    value: V
    expires_at: float


class _InFlight(Generic[V]):
    def __init__(self, task: asyncio.Task[V]):
        self.task = task
        self.waiters = 0
        self.done = asyncio.Event()


class SingleFlightCache(Generic[K, V]):
    """In-memory async TTL cache with single-flight request deduplication."""

    def __init__(
        self,
        ttl_seconds: float = 3600.0,
        *,
        max_entries: int = 512,
        stale_on_error: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.ttl_seconds = ttl_seconds
        self.max_entries = max(1, max_entries)
        self.stale_on_error = stale_on_error
        self._clock = clock
        self._entries: OrderedDict[K, _CacheEntry[V]] = OrderedDict()
        self._in_flight: dict[K, _InFlight[V]] = {}
        self._cancelling: dict[K, _InFlight[V]] = {}

    def get_if_fresh(self, key: K) -> Optional[V]:
        """Return cached value if present and not expired, else None."""
        entry = self._entries.get(key)
        if entry is None:
            return None
        if self._clock() < entry.expires_at:
            self._entries.move_to_end(key)
            return entry.value
        return None

    def get_stale(self, key: K) -> Optional[V]:
        """Return cached value even if expired, or None if absent."""
        entry = self._entries.get(key)
        return entry.value if entry is not None else None

    def set(self, key: K, value: V, ttl_seconds: Optional[float] = None) -> None:
        """Insert or update a cached entry."""
        ttl = self.ttl_seconds if ttl_seconds is None else ttl_seconds
        self._entries[key] = _CacheEntry(value=value, expires_at=self._clock() + ttl)
        self._entries.move_to_end(key)
        self._evict_if_needed()

    def invalidate(self, key: K) -> None:
        """Remove a cached entry (does not disturb any active in-flight fetch)."""
        self._entries.pop(key, None)

    def clear(self) -> None:
        """Clear all cached values."""
        self._entries.clear()

    @property
    def in_flight_count(self) -> int:
        """Number of currently executing single-flight upstream fetches."""
        return len(self._in_flight)

    def _evict_if_needed(self) -> None:
        now = self._clock()
        expired_keys = [k for k, entry in self._entries.items() if now >= entry.expires_at]
        for k in expired_keys:
            if len(self._entries) <= self.max_entries:
                break
            self._entries.pop(k, None)
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)

    async def get_or_load(
        self,
        key: K,
        loader: Callable[[], Awaitable[V]],
        *,
        ttl_seconds: Optional[float] = None,
    ) -> V:
        """Return fresh cached value or coalesce concurrent calls into one ``loader()`` run."""
        while True:
            now = self._clock()
            existing = self._entries.get(key)
            if existing is not None and now < existing.expires_at:
                self._entries.move_to_end(key)
                return existing.value

            cancelling = self._cancelling.get(key)
            if cancelling is not None and not cancelling.done.is_set():
                # Wait for any unwinding cancelled loader on this key before starting another
                # so at most one loader executes concurrently per key (peak_active <= 1).
                await cancelling.done.wait()
                continue

            flight = self._in_flight.get(key)
            if flight is None:
                flight = self._start_flight(key, loader, ttl_seconds)

            flight.waiters += 1
            try:
                return await asyncio.shield(flight.task)
            except Exception:
                if self.stale_on_error:
                    stale = self._entries.get(key)
                    if stale is not None:
                        return stale.value
                raise
            finally:
                flight.waiters -= 1
                if flight.waiters <= 0 and not flight.task.done():
                    if self._in_flight.get(key) is flight:
                        del self._in_flight[key]
                        self._cancelling[key] = flight
                    flight.task.cancel()

    def _start_flight(
        self,
        key: K,
        loader: Callable[[], Awaitable[V]],
        ttl_seconds: Optional[float],
    ) -> _InFlight[V]:
        flight_ref: list[_InFlight[V]] = []

        def _cleanup() -> None:
            if not flight_ref:
                return
            fl = flight_ref[0]
            if self._in_flight.get(key) is fl:
                del self._in_flight[key]
            if self._cancelling.get(key) is fl:
                del self._cancelling[key]
            fl.done.set()

        async def _run() -> V:
            try:
                value = await loader()
                self.set(key, value, ttl_seconds=ttl_seconds)
                return value
            finally:
                # Always remove this flight slot so errors/cancellations never poison the cache.
                _cleanup()

        task: asyncio.Task[V] = asyncio.create_task(_run())
        flight = _InFlight(task=task)
        flight_ref.append(flight)
        self._in_flight[key] = flight

        def _on_done(done_task: asyncio.Task[V]) -> None:
            _cleanup()
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_on_done)
        return flight
