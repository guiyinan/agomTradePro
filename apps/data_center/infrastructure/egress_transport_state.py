"""Shared egress circuit, concurrency and request-local failure state."""

from __future__ import annotations

import logging
import threading
from typing import Any

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger("apps.data_center.infrastructure.egress_transport")


class _RequestBackendState(threading.local):
    """Keep failure classifications local to the synchronous request thread."""

    def __init__(self) -> None:
        self.backend_unavailable = False
        self.cache_unavailable = False


class _SharedEgressState:
    """Use Redis atomics in production and a bounded local fallback in tests.

    Production workers must share the limiter state.  A local counter is only
    suitable for development and tests because each worker would otherwise
    get its own independent concurrency budget.
    """

    _acquire_script = """
    local current = tonumber(redis.call('GET', KEYS[1]) or '0')
    local limit = tonumber(ARGV[1])
    if current >= limit then return 0 end
    redis.call('INCR', KEYS[1])
    redis.call('EXPIRE', KEYS[1], ARGV[2])
    return 1
    """
    _release_script = """
    local current = tonumber(redis.call('GET', KEYS[1]) or '0')
    if current <= 1 then redis.call('DEL', KEYS[1]); return 0 end
    return redis.call('DECR', KEYS[1])
    """

    def __init__(self) -> None:
        self._redis: Any | None = None
        self._redis_checked = False
        self._local_counts: dict[str, int] = {}
        self._lock = threading.Lock()
        self._request_state = _RequestBackendState()

    def acquire(self, key: str, limit: int, *, ttl_seconds: int = 90) -> bool:
        """Acquire one shared endpoint slot."""

        self._request_state.backend_unavailable = False
        redis_client = self._redis_client()
        if redis_client is not None:
            try:
                return bool(redis_client.eval(self._acquire_script, 1, key, limit, ttl_seconds))
            except Exception as exc:
                logger.warning("egress Redis limiter unavailable: %s", type(exc).__name__)
                if self._requires_shared_state():
                    self._request_state.backend_unavailable = True
                    return False
        elif self._requires_shared_state():
            logger.error("egress Redis limiter is required but unavailable")
            self._request_state.backend_unavailable = True
            return False
        with self._lock:
            current = self._local_counts.get(key, 0)
            if current >= limit:
                return False
            self._local_counts[key] = current + 1
            return True

    def backend_unavailable(self) -> bool:
        """Return whether the latest acquire failed closed for missing Redis."""

        return self._request_state.backend_unavailable

    def release(self, key: str) -> None:
        """Release one shared endpoint slot."""

        redis_client = self._redis_client()
        if redis_client is not None:
            try:
                redis_client.eval(self._release_script, 1, key)
                return
            except Exception as exc:
                logger.warning("egress Redis limiter release unavailable: %s", type(exc).__name__)
                if self._requires_shared_state():
                    return
        elif self._requires_shared_state():
            return
        with self._lock:
            current = self._local_counts.get(key, 0)
            if current <= 1:
                self._local_counts.pop(key, None)
            else:
                self._local_counts[key] = current - 1

    def circuit_open(self, key: str) -> bool:
        """Return whether a shared circuit is currently open."""

        self._request_state.cache_unavailable = False
        self._request_state.backend_unavailable = False
        try:
            return bool(cache.get(f"{key}:open"))
        except Exception as exc:
            logger.warning("egress circuit read unavailable: %s", type(exc).__name__)
            if self._requires_shared_state():
                self._request_state.cache_unavailable = True
            return False

    def shared_state_unavailable(self) -> bool:
        """Return whether a production request must fail closed for shared state."""

        return self._requires_shared_state() and (
            self._request_state.backend_unavailable or self._request_state.cache_unavailable
        )

    def failure(self, key: str, *, threshold: int = 3, ttl_seconds: int = 300) -> None:
        """Record one failure and open the shared circuit at the threshold."""

        failure_key = f"{key}:failures"
        try:
            if not cache.add(failure_key, 1, timeout=ttl_seconds):
                cache.incr(failure_key)
            failures = int(cache.get(failure_key, 0) or 0)
            if failures >= threshold:
                cache.set(f"{key}:open", 1, timeout=ttl_seconds)
        except Exception as exc:
            logger.warning("egress circuit failure state unavailable: %s", type(exc).__name__)
            if self._requires_shared_state():
                self._request_state.cache_unavailable = True

    def success(self, key: str) -> None:
        """Clear shared failure state after a successful request."""

        try:
            cache.delete(f"{key}:failures")
            cache.delete(f"{key}:open")
        except Exception as exc:
            logger.warning("egress circuit success state unavailable: %s", type(exc).__name__)
            if self._requires_shared_state():
                self._request_state.cache_unavailable = True

    def _redis_client(self) -> Any | None:
        """Build one optional Redis client from the configured cache URL."""

        if self._redis_checked:
            return self._redis
        self._redis_checked = True
        redis_url = str(getattr(settings, "REDIS_URL", "") or "").strip()
        if not redis_url.startswith(("redis://", "rediss://")):
            return None
        try:
            import redis

            self._redis = redis.Redis.from_url(
                redis_url, socket_timeout=1, socket_connect_timeout=1
            )
        except (ImportError, TypeError, ValueError):
            self._redis = None
        return self._redis

    @staticmethod
    def _requires_shared_state() -> bool:
        """Require Redis in production while keeping local development usable."""

        return not bool(getattr(settings, "DEBUG", True))
