"""API security: optional ``X-API-Key`` authentication and per-IP rate limiting.

Both protections are **opt-in** via environment variables so existing
localhost / private-network deployments keep working unchanged:

* ``SHERLOCK_API_KEY``
    When set to a non-empty value, every request to a protected path must carry
    a matching ``X-API-Key`` header. Unset or empty disables authentication.
    The health endpoint and the API documentation routes stay open.

* ``RATE_LIMIT_ENABLED`` / ``RATE_LIMIT_MAX_REQUESTS`` / ``RATE_LIMIT_WINDOW_SECONDS``
    When ``RATE_LIMIT_ENABLED`` is truthy, an in-memory token bucket limits how
    many requests a single client IP may make within a rolling window. Open
    paths (``/health`` and docs) are exempt so container health checks never
    consume quota.

The authentication check is exposed as a FastAPI dependency (see
:func:`make_api_key_dependency`) so it participates in normal request handling,
while rate limiting is implemented as a lightweight pure-ASGI middleware that
runs before routing and never buffers the request body.
"""

from __future__ import annotations

import math
import os
import secrets
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Tuple

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

# Header used to transport the API key.
API_KEY_HEADER = "X-API-Key"

# Paths that never require an API key and are exempt from rate limiting.
# ``/health`` is used by container health checks; the docs routes let the
# interactive API reference stay usable.
OPEN_PATHS = frozenset({"/health", "/docs", "/redoc", "/openapi.json"})

DEFAULT_MAX_REQUESTS = 120
DEFAULT_WINDOW_SECONDS = 60.0


def _env_flag(name: str, default: bool = False) -> bool:
    """Read a boolean environment variable (``1/true/yes/on`` are truthy)."""
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


def is_open_path(path: str) -> bool:
    """Return ``True`` for paths that bypass authentication and rate limiting."""
    if path in OPEN_PATHS:
        return True
    # Swagger UI sub-resources such as /docs/oauth2-redirect.
    if path.startswith("/docs/"):
        return True
    return False


class APIKeyAuth:
    """Validates the ``X-API-Key`` header against ``SHERLOCK_API_KEY``."""

    def __init__(self, api_key: str = "") -> None:
        self._api_key = (api_key or "").strip()

    @classmethod
    def from_env(cls) -> "APIKeyAuth":
        return cls(os.environ.get("SHERLOCK_API_KEY", ""))

    @property
    def enabled(self) -> bool:
        """Authentication is active only when a non-empty key is configured."""
        return bool(self._api_key)

    def check(self, provided_key: str) -> bool:
        """Compare the provided key with the configured key in constant time."""
        if not self.enabled:
            return True
        provided = (provided_key or "").strip().encode("utf-8")
        expected = self._api_key.encode("utf-8")
        return secrets.compare_digest(provided, expected)


def make_api_key_dependency(auth: APIKeyAuth):
    """Build a FastAPI dependency that enforces the API key on protected paths.

    The dependency is a no-op when authentication is disabled, for CORS preflight
    requests (which never carry the key) and for open paths.
    """

    async def verify_api_key(request: Request) -> None:
        if not auth.enabled:
            return
        if request.method == "OPTIONS":  # CORS preflight carries no key
            return
        if is_open_path(request.url.path):
            return
        provided = request.headers.get(API_KEY_HEADER, "")
        if not auth.check(provided):
            raise HTTPException(
                status_code=401,
                detail="Invalid or missing API key. Send it in the "
                f"'{API_KEY_HEADER}' header.",
            )

    return verify_api_key


@dataclass(frozen=True)
class RateLimitResult:
    """Outcome of a single rate-limit check."""

    allowed: bool
    retry_after: float
    remaining: int


class TokenBucketRateLimiter:
    """Simple in-memory token bucket keyed by client identifier.

    Each key gets a bucket that starts full (``max_requests`` tokens) and refills
    continuously at ``max_requests / window_seconds`` tokens per second. A request
    consumes one token; when none are available the request is rejected until the
    bucket refills. State is process-local and best-effort (suitable for a single
    uvicorn worker, which is how the Docker image runs it).
    """

    def __init__(
        self,
        enabled: bool,
        max_requests: int,
        window_seconds: float,
        time_func: Callable[[], float] = time.monotonic,
    ) -> None:
        self._enabled = enabled
        self._max_requests = max(1, int(max_requests))
        self._window_seconds = max(0.001, float(window_seconds))
        self._time_func = time_func
        # key -> [tokens, last_refill_timestamp]
        self._buckets: Dict[str, List[float]] = {}
        self._max_tracked_keys = 10000

    @classmethod
    def from_env(cls) -> "TokenBucketRateLimiter":
        return cls(
            enabled=_env_flag("RATE_LIMIT_ENABLED", default=False),
            max_requests=_env_int("RATE_LIMIT_MAX_REQUESTS", DEFAULT_MAX_REQUESTS),
            window_seconds=_env_float("RATE_LIMIT_WINDOW_SECONDS", DEFAULT_WINDOW_SECONDS),
        )

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def max_requests(self) -> int:
        return self._max_requests

    @property
    def window_seconds(self) -> float:
        return self._window_seconds

    def is_limited_path(self, path: str) -> bool:
        """Rate limiting applies to every path except the open allowlist."""
        return self._enabled and not is_open_path(path)

    def allow(self, key: str) -> RateLimitResult:
        """Consume one token for ``key`` and report whether the request passes."""
        now = self._time_func()
        refill_per_second = self._max_requests / self._window_seconds
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = [float(self._max_requests), now]
            self._buckets[key] = bucket

        tokens, last_refill = bucket[0], bucket[1]
        elapsed = max(0.0, now - last_refill)
        tokens = min(float(self._max_requests), tokens + elapsed * refill_per_second)
        bucket[1] = now

        if tokens >= 1.0:
            bucket[0] = tokens - 1.0
            self._prune(now)
            return RateLimitResult(True, 0.0, int(tokens - 1.0))

        bucket[0] = tokens
        if refill_per_second > 0:
            retry_after = (1.0 - tokens) / refill_per_second
        else:  # pragma: no cover - window is always > 0 by construction
            retry_after = self._window_seconds
        return RateLimitResult(False, retry_after, 0)

    def reset(self) -> None:
        """Drop all bucket state (used by tests)."""
        self._buckets.clear()

    def _prune(self, now: float) -> None:
        """Keep the bucket map bounded so it cannot grow without limit."""
        if len(self._buckets) <= self._max_tracked_keys:
            return
        idle_limit = self._window_seconds * 2
        stale = [key for key, bucket in self._buckets.items() if now - bucket[1] > idle_limit]
        for key in stale:
            del self._buckets[key]
        overflow = len(self._buckets) - self._max_tracked_keys
        if overflow > 0:
            by_recency = sorted(self._buckets.items(), key=lambda item: item[1][1])
            for key, _ in by_recency[:overflow]:
                del self._buckets[key]


class RateLimitMiddleware:
    """Pure-ASGI middleware applying :class:`TokenBucketRateLimiter` per client IP.

    It deliberately does not read or buffer the request body, so file uploads and
    streaming responses are unaffected. ``OPTIONS`` (CORS preflight) and open
    paths pass through untouched.
    """

    def __init__(self, app: ASGIApp, rate_limiter: TokenBucketRateLimiter) -> None:
        self.app = app
        self.rate_limiter = rate_limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope, receive)
        if request.method == "OPTIONS":
            await self.app(scope, receive, send)
            return

        path = request.url.path
        if not self.rate_limiter.is_limited_path(path):
            await self.app(scope, receive, send)
            return

        client_host = request.client.host if request.client else "unknown"
        result = self.rate_limiter.allow(client_host)
        if not result.allowed:
            retry_after = max(1, math.ceil(result.retry_after))
            response = JSONResponse(
                {"detail": "Rate limit exceeded. Please retry later."},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)