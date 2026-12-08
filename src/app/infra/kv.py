"""Redis helpers: rate-limit windows, JSON cache, a concurrency slot and a circuit breaker.

Redis is an accelerator, not a source of truth (tickets, outbox and reminders are in
PostgreSQL). If Redis is unreachable every helper falls back to a process-local store, so
the system degrades (limits per process instead of global, no shared cache) instead of failing.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from contextlib import contextmanager

import redis

from app.config import get_settings

log = logging.getLogger("kv")


class _Memory:
    """Minimal in-process stand-in used while Redis is down."""

    def __init__(self):
        self.d: dict[str, tuple[object, float | None]] = {}
        self.lock = threading.Lock()

    def _alive(self, k):
        v = self.d.get(k)
        if v and v[1] is not None and v[1] < time.time():
            self.d.pop(k, None)
            return None
        return v

    def incr(self, k, ttl):
        with self.lock:
            v = self._alive(k)
            n = (int(v[0]) if v else 0) + 1
            self.d[k] = (n, v[1] if v else time.time() + ttl)
            return n

    def get(self, k):
        with self.lock:
            v = self._alive(k)
            return v[0] if v else None

    def set(self, k, val, ttl=None, nx=False):
        with self.lock:
            if nx and self._alive(k):
                return False
            self.d[k] = (val, time.time() + ttl if ttl else None)
            return True

    def delete(self, k):
        with self.lock:
            self.d.pop(k, None)


_mem = _Memory()
_client: redis.Redis | None = None
_down_until = 0.0


def client() -> redis.Redis | None:
    """Redis client, or None while Redis is considered down (re-tried every 10 s)."""
    global _client, _down_until
    if time.time() < _down_until:
        return None
    try:
        if _client is None:
            _client = redis.Redis.from_url(get_settings().redis_url, socket_timeout=0.3, socket_connect_timeout=0.3,
                                           decode_responses=True)
        _client.ping()
        return _client
    except redis.RedisError:
        _down_until = time.time() + 10
        log.warning("Redis unavailable - using in-process fallback")
        return None


def available() -> bool:
    return client() is not None


# --- rate limiting (fixed window) ------------------------------------------------------------
def hit(key: str, window_s: int) -> int:
    """Count one event in the current window and return the count so far."""
    k = f"rl:{key}:{int(time.time() // window_s)}"
    r = client()
    if r is None:
        return _mem.incr(k, window_s)
    try:
        p = r.pipeline()
        p.incr(k)
        p.expire(k, window_s + 1)
        return int(p.execute()[0])
    except redis.RedisError:
        return _mem.incr(k, window_s)


def allow(key: str, limit: int, window_s: int) -> bool:
    return hit(key, window_s) <= limit


# --- cache -------------------------------------------------------------------------------------
def cache_get(key: str):
    r = client()
    try:
        raw = r.get(f"c:{key}") if r else _mem.get(f"c:{key}")
    except redis.RedisError:
        raw = None
    return json.loads(raw) if raw else None


def cache_set(key: str, value, ttl: int | None = None) -> None:
    ttl = ttl or get_settings().cache_ttl_s
    raw = json.dumps(value, default=str)
    r = client()
    try:
        r.set(f"c:{key}", raw, ex=ttl) if r else _mem.set(f"c:{key}", raw, ttl)
    except redis.RedisError:
        _mem.set(f"c:{key}", raw, ttl)


def cache_bump(namespace: str) -> None:
    """Invalidate a namespace by bumping its version (used after re-ingestion / re-indexing)."""
    r = client()
    try:
        r.incr(f"v:{namespace}") if r else _mem.incr(f"v:{namespace}", 10**9)
    except redis.RedisError:
        _mem.incr(f"v:{namespace}", 10**9)


def cache_version(namespace: str) -> str:
    r = client()
    try:
        v = r.get(f"v:{namespace}") if r else _mem.get(f"v:{namespace}")
    except redis.RedisError:
        v = None
    return str(v or 0)


# --- concurrency slot (e.g. one model call at a time on one GPU) ------------------------------
@contextmanager
def slot(name: str, capacity: int, wait_s: float, hold_s: int = 300):
    """Acquire one of `capacity` slots or raise TimeoutError after `wait_s` (callers degrade)."""
    deadline, token, key = time.time() + wait_s, f"{time.time()}-{threading.get_ident()}", None
    while key is None:
        for i in range(capacity):
            k = f"slot:{name}:{i}"
            r = client()
            try:
                ok = r.set(k, token, nx=True, ex=hold_s) if r else _mem.set(k, token, hold_s, nx=True)
            except redis.RedisError:
                ok = _mem.set(k, token, hold_s, nx=True)
            if ok:
                key = k
                break
        if key is None:
            if time.time() > deadline:
                raise TimeoutError(f"no free {name} slot")
            time.sleep(0.2)
    try:
        yield
    finally:
        r = client()
        try:
            if r and r.get(key) == token:
                r.delete(key)
            elif not r:
                _mem.delete(key)
        except redis.RedisError:
            _mem.delete(key)


# --- circuit breaker ---------------------------------------------------------------------------
def breaker_open(name: str) -> bool:
    r = client()
    try:
        return bool(r.get(f"brk:{name}:open") if r else _mem.get(f"brk:{name}:open"))
    except redis.RedisError:
        return bool(_mem.get(f"brk:{name}:open"))


def breaker_failure(name: str) -> None:
    s = get_settings()
    if hit(f"brk:{name}:fail", s.breaker_window_s) >= s.breaker_failures:
        r = client()
        try:
            r.set(f"brk:{name}:open", "1", ex=s.breaker_cooldown_s) if r else _mem.set(f"brk:{name}:open", "1", s.breaker_cooldown_s)
        except redis.RedisError:
            _mem.set(f"brk:{name}:open", "1", s.breaker_cooldown_s)
        log.warning("circuit %s OPEN for %ss", name, s.breaker_cooldown_s)


def breaker_reset(name: str) -> None:
    r = client()
    try:
        r.delete(f"brk:{name}:open") if r else _mem.delete(f"brk:{name}:open")
    except redis.RedisError:
        _mem.delete(f"brk:{name}:open")
