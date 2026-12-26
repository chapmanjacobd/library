"""Concurrency, rate limiting, and backpressure primitives for HTTP work."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlparse


class RateLimiter:
    """Token bucket limiter shared by threads."""

    def __init__(self, rate: float, period: float = 1.0, *, burst: float | None = None, clock=time.monotonic, sleep=time.sleep):
        if rate < 0:
            raise ValueError("rate must be >= 0")
        self.rate = float(rate)
        self.period = float(period)
        self.burst = float(burst if burst is not None else max(self.rate * self.period, 1.0))
        self._tokens = self.burst
        self._updated = clock()
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()

    def acquire(self, tokens: float = 1.0) -> None:
        if self.rate <= 0:
            return
        tokens = float(tokens)
        while True:
            with self._lock:
                now = self._clock()
                elapsed = max(0.0, now - self._updated)
                self._updated = now
                self._tokens = min(self.burst, self._tokens + elapsed * self.rate / self.period)
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return
                wait = (tokens - self._tokens) * self.period / self.rate
            self._sleep(wait)


class HostLimiter:
    """Limit concurrent slots per host, globally, and optionally by request rate."""

    def __init__(
        self,
        *,
        per_host: int | None = 4,
        total: int | None = None,
        rate: float = 0,
        rate_period: float = 1.0,
    ):
        self.per_host = per_host or None
        self.total = total or None
        self._lock = threading.Lock()
        self._host_sems: dict[str, threading.BoundedSemaphore] = {}
        self._total_sem = threading.BoundedSemaphore(self.total) if self.total else None
        self._rate_limiter = RateLimiter(rate, rate_period) if rate and rate > 0 else None

    @staticmethod
    def host_for(url: str) -> str:
        parsed = urlparse(url)
        return (parsed.netloc or parsed.path).lower()

    def _host_sem(self, host: str) -> threading.BoundedSemaphore | None:
        if not self.per_host:
            return None
        with self._lock:
            sem = self._host_sems.get(host)
            if sem is None:
                sem = self._host_sems[host] = threading.BoundedSemaphore(self.per_host)
            return sem

    @contextlib.contextmanager
    def slot(self, url: str):
        host = self.host_for(url)
        host_sem = self._host_sem(host)
        if self._total_sem is not None:
            self._total_sem.acquire()
        try:
            if host_sem is not None:
                host_sem.acquire()
            try:
                if self._rate_limiter is not None:
                    self._rate_limiter.acquire()
                yield
            finally:
                if host_sem is not None:
                    host_sem.release()
        finally:
            if self._total_sem is not None:
                self._total_sem.release()


class Capacity:
    """Track queued work and pause producers when the queue gets too deep.

    Mirrors cyberdrop-dl's ``Capacity``: once waiting exceeds the overload
    threshold, callers of ``wait`` block until waiting drops back below
    ``limit``. The threshold is ``max(limit * 1.2, limit + 10)``.
    """

    def __init__(self, limit: int = 50):
        if limit < 1:
            raise ValueError("limit must be >= 1")
        self.limit = limit
        self.waiting = 0
        self._overloaded = False
        self._condition = threading.Condition()

    def is_overloaded(self) -> bool:
        return self.waiting > max(self.limit * 1.2, self.limit + 10)

    def has_capacity(self) -> bool:
        return self.waiting < self.limit

    @contextlib.contextmanager
    def task(self):
        with self._condition:
            self.waiting += 1
            if not self._overloaded and self.is_overloaded():
                self._overloaded = True
        try:
            yield
        finally:
            with self._condition:
                self.waiting -= 1
                if self._overloaded and self.has_capacity():
                    self._overloaded = False
                    self._condition.notify_all()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait until the queue is no longer overloaded. Returns False on timeout."""
        with self._condition:
            if not self._overloaded and self.is_overloaded():
                self._overloaded = True
            if not self._overloaded:
                return True
            return self._condition.wait_for(self.has_capacity, timeout=timeout)


_target_locks: dict[str, tuple[threading.RLock, int]] = {}
_target_locks_guard = threading.Lock()


@contextlib.contextmanager
def target_lock(path: str | os.PathLike):
    """Serialize work on the same destination path across threads."""
    key = os.path.abspath(os.fspath(path))
    with _target_locks_guard:
        entry = _target_locks.get(key)
        if entry is None:
            lock = threading.RLock()
            count = 0
        else:
            lock, count = entry
        _target_locks[key] = (lock, count + 1)

    lock.acquire()
    try:
        yield
    finally:
        lock.release()
        with _target_locks_guard:
            _, count = _target_locks[key]
            if count <= 1:
                _target_locks.pop(key, None)
            else:
                _target_locks[key] = (lock, count - 1)
