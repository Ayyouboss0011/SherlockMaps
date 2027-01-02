"""Tests for API key authentication and rate limiting (F05).

Everything runs offline: the rate limiter uses an injectable clock and the
endpoint tests use FastAPI's TestClient against freshly built apps.

API key values are generated at runtime (``secrets.token_hex``) rather than
written as literals, so the tests never embed a static credential in source.
"""

import asyncio
import os
import secrets
import tempfile

# Point persisted data dirs at temp locations BEFORE importing the API server
# (module-level singletons read these environment variables at import time).
os.environ.setdefault("JOBS_DATA_DIR", tempfile.mkdtemp(prefix="sm-f05-jobs-"))
os.environ.setdefault("SMTP_DATA_DIR", tempfile.mkdtemp(prefix="sm-f05-smtp-"))

import pytest  # noqa: E402
from fastapi import Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from core.api.security import (  # noqa: E402
    APIKeyAuth,
    RateLimitMiddleware,
    TokenBucketRateLimiter,
    is_open_path,
    make_api_key_dependency,
)


def new_key() -> str:
    """Return a fresh random API key (never a literal in source)."""
    return secrets.token_hex(16)


class FakeClock:
    """Deterministic monotonic clock for rate limiter tests."""

    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# ---------------------------------------------------------------------------
# ASGI scope / request helpers
# ---------------------------------------------------------------------------


def _http_scope(method="GET", path="/status", client_ip="1.2.3.4", headers=None):
    raw_headers = [
        (k.lower().encode("latin-1"), v.encode("latin-1"))
        for k, v in (headers or {}).items()
    ]
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": b"",
        "headers": raw_headers,
        "client": (client_ip, 12345),
        "server": ("testserver", 80),
        "scheme": "http",
        "root_path": "",
    }


async def _receive():
    return {"type": "http.request", "body": b"", "more_body": False}


def _make_request(method="GET", path="/status", headers=None, client_ip="1.2.3.4"):
    return Request(_http_scope(method, path, client_ip, headers), _receive)


async def _fail_receive():
    raise AssertionError("receive should not be called")


async def _fail_send(message):
    raise AssertionError("send should not be called")


# ---------------------------------------------------------------------------
# APIKeyAuth
# ---------------------------------------------------------------------------


class TestAPIKeyAuth:
    def test_disabled_when_env_missing(self, monkeypatch):
        monkeypatch.delenv("SHERLOCK_API_KEY", raising=False)
        assert APIKeyAuth.from_env().enabled is False

    def test_disabled_when_env_empty(self, monkeypatch):
        monkeypatch.setenv("SHERLOCK_API_KEY", "   ")
        assert APIKeyAuth.from_env().enabled is False

    def test_enabled_when_key_set(self, monkeypatch):
        key = new_key()
        monkeypatch.setenv("SHERLOCK_API_KEY", f"  {key}  ")
        auth = APIKeyAuth.from_env()
        assert auth.enabled is True
        assert auth.check(key) is True

    def test_check_passes_anything_when_disabled(self):
        auth = APIKeyAuth("")
        assert auth.check("") is True
        assert auth.check(new_key()) is True

    def test_check_rejects_wrong_key(self):
        key = new_key()
        auth = APIKeyAuth(key)
        assert auth.check(new_key()) is False  # a different random key
        assert auth.check("") is False
        assert auth.check(key[:-1]) is False  # truncated

    def test_check_strips_surrounding_whitespace(self):
        key = new_key()
        auth = APIKeyAuth(key)
        assert auth.check(f"  {key}  ") is True


# ---------------------------------------------------------------------------
# is_open_path
# ---------------------------------------------------------------------------


class TestOpenPaths:
    @pytest.mark.parametrize(
        "path",
        ["/health", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"],
    )
    def test_open_paths(self, path):
        assert is_open_path(path) is True

    @pytest.mark.parametrize(
        "path",
        [
            "/status",
            "/stats",
            "/crawl",
            "/crawl/history",
            "/email-crawl",
            "/emails",
            "/emails/send",
            "/smtp/settings",
            "/smtp/test",
            "/templates",
            "/results",
            "/healthcheck",  # must not bypass via prefix
            "/docs-extra",  # must not bypass via prefix
        ],
    )
    def test_protected_paths(self, path):
        assert is_open_path(path) is False


# ---------------------------------------------------------------------------
# TokenBucketRateLimiter (unit, fake clock)
# ---------------------------------------------------------------------------


class TestTokenBucketRateLimiter:
    def test_disabled_limiter_never_limits(self):
        limiter = TokenBucketRateLimiter(enabled=False, max_requests=2, window_seconds=60)
        assert limiter.is_limited_path("/status") is False
        assert limiter.is_limited_path("/health") is False

    def test_open_paths_are_exempt(self):
        limiter = TokenBucketRateLimiter(enabled=True, max_requests=2, window_seconds=60)
        assert limiter.is_limited_path("/health") is False
        assert limiter.is_limited_path("/docs") is False
        assert limiter.is_limited_path("/openapi.json") is False
        assert limiter.is_limited_path("/status") is True

    def test_allows_up_to_capacity_then_denies(self):
        clock = FakeClock()
        limiter = TokenBucketRateLimiter(True, max_requests=3, window_seconds=60, time_func=clock)
        assert [limiter.allow("1.2.3.4").allowed for _ in range(3)] == [True, True, True]
        denied = limiter.allow("1.2.3.4")
        assert denied.allowed is False
        # 3 tokens over 60s => one token every 20s.
        assert 0 < denied.retry_after <= 20

    def test_refill_restores_capacity_after_full_window(self):
        clock = FakeClock()
        limiter = TokenBucketRateLimiter(True, max_requests=3, window_seconds=60, time_func=clock)
        for _ in range(3):
            limiter.allow("1.2.3.4")
        assert limiter.allow("1.2.3.4").allowed is False
        clock.advance(60)
        assert limiter.allow("1.2.3.4").allowed is True

    def test_partial_refill(self):
        clock = FakeClock()
        # 4 tokens per 40s => 0.1 tokens/s => 10s gives exactly 1 token back.
        limiter = TokenBucketRateLimiter(True, max_requests=4, window_seconds=40, time_func=clock)
        for _ in range(4):
            limiter.allow("1.2.3.4")
        assert limiter.allow("1.2.3.4").allowed is False
        clock.advance(10)
        assert limiter.allow("1.2.3.4").allowed is True
        # Only one token was refilled, so the next request is denied again.
        assert limiter.allow("1.2.3.4").allowed is False

    def test_separate_buckets_per_key(self):
        clock = FakeClock()
        limiter = TokenBucketRateLimiter(True, max_requests=1, window_seconds=60, time_func=clock)
        assert limiter.allow("1.1.1.1").allowed is True
        assert limiter.allow("1.1.1.1").allowed is False
        # A different client IP has its own full bucket.
        assert limiter.allow("2.2.2.2").allowed is True

    def test_tokens_never_exceed_capacity(self):
        clock = FakeClock()
        limiter = TokenBucketRateLimiter(True, max_requests=2, window_seconds=10, time_func=clock)
        clock.advance(10_000)  # long idle period must not build a huge burst
        assert [limiter.allow("1.2.3.4").allowed for _ in range(2)] == [True, True]
        assert limiter.allow("1.2.3.4").allowed is False

    def test_remaining_count_decreases(self):
        clock = FakeClock()
        limiter = TokenBucketRateLimiter(True, max_requests=3, window_seconds=60, time_func=clock)
        assert limiter.allow("k").remaining == 2
        assert limiter.allow("k").remaining == 1
        assert limiter.allow("k").remaining == 0
        assert limiter.allow("k").allowed is False

    def test_prune_drops_idle_and_overflow_keys(self):
        clock = FakeClock()
        limiter = TokenBucketRateLimiter(True, max_requests=5, window_seconds=10, time_func=clock)
        limiter._max_tracked_keys = 3  # shrink the cap to exercise pruning
        for i in range(3):
            limiter.allow(f"idle-{i}")
        clock.advance(200)  # > 2 * window => these are idle
        for i in range(3):
            limiter.allow(f"fresh-{i}")
            clock.advance(0.001)
        # Bounded size, idle keys evicted, fresh keys kept.
        assert len(limiter._buckets) <= 3
        assert "idle-0" not in limiter._buckets
        assert "fresh-2" in limiter._buckets

    def test_reset_clears_buckets(self):
        limiter = TokenBucketRateLimiter(True, max_requests=1, window_seconds=60)
        limiter.allow("k")
        limiter.reset()
        assert limiter.allow("k").allowed is True

    def test_from_env_defaults(self, monkeypatch):
        for var in ("RATE_LIMIT_ENABLED", "RATE_LIMIT_MAX_REQUESTS", "RATE_LIMIT_WINDOW_SECONDS"):
            monkeypatch.delenv(var, raising=False)
        limiter = TokenBucketRateLimiter.from_env()
        assert limiter.enabled is False
        assert limiter.max_requests == 120
        assert limiter.window_seconds == 60.0

    def test_from_env_custom_values(self, monkeypatch):
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_MAX_REQUESTS", "42")
        monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "30")
        limiter = TokenBucketRateLimiter.from_env()
        assert limiter.enabled is True
        assert limiter.max_requests == 42
        assert limiter.window_seconds == 30.0

    def test_from_env_invalid_values_fall_back(self, monkeypatch):
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "maybe")
        monkeypatch.setenv("RATE_LIMIT_MAX_REQUESTS", "not-a-number")
        monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "")
        limiter = TokenBucketRateLimiter.from_env()
        assert limiter.enabled is False
        assert limiter.max_requests == 120
        assert limiter.window_seconds == 60.0


# ---------------------------------------------------------------------------
# make_api_key_dependency (unit)
# ---------------------------------------------------------------------------


class TestApiKeyDependency:
    def test_dependency_is_noop_when_disabled(self):
        dep = make_api_key_dependency(APIKeyAuth(""))
        asyncio.run(dep(_make_request(path="/status", headers={})))  # must not raise

    def test_dependency_raises_when_enabled_and_key_missing(self):
        from fastapi import HTTPException

        dep = make_api_key_dependency(APIKeyAuth(new_key()))
        with pytest.raises(HTTPException) as excinfo:
            asyncio.run(dep(_make_request(path="/status", headers={})))
        assert excinfo.value.status_code == 401

    def test_dependency_allows_correct_key(self):
        key = new_key()
        dep = make_api_key_dependency(APIKeyAuth(key))
        asyncio.run(dep(_make_request(path="/status", headers={"X-API-Key": key})))

    def test_dependency_allows_open_path_even_when_enabled(self):
        dep = make_api_key_dependency(APIKeyAuth(new_key()))
        asyncio.run(dep(_make_request(path="/health", headers={})))  # must not raise


# ---------------------------------------------------------------------------
# Integration: real app via TestClient
# ---------------------------------------------------------------------------


def _build_app(monkeypatch, *, api_key=None, rate_limit=None):
    """Create a fresh app with the given security environment."""
    if api_key is None:
        monkeypatch.delenv("SHERLOCK_API_KEY", raising=False)
    else:
        monkeypatch.setenv("SHERLOCK_API_KEY", api_key)

    for var in ("RATE_LIMIT_ENABLED", "RATE_LIMIT_MAX_REQUESTS", "RATE_LIMIT_WINDOW_SECONDS"):
        monkeypatch.delenv(var, raising=False)
    if rate_limit:
        for key, value in rate_limit.items():
            monkeypatch.setenv(key, str(value))

    from core.api import server

    return server._create_app()


class TestAuthEndpoints:
    def test_auth_disabled_by_default(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch))
        assert client.get("/status").status_code == 200
        assert client.get("/emails").status_code == 200
        # Unknown job on a protected group still proves routing works unauthed.
        assert client.post("/email-crawl", json={"job_id": "nope"}).status_code == 404

    def test_protected_endpoint_requires_key(self, monkeypatch):
        key = new_key()
        client = TestClient(_build_app(monkeypatch, api_key=key))

        missing = client.get("/status")
        assert missing.status_code == 401
        assert "API key" in missing.json()["detail"]

        wrong = client.get("/status", headers={"X-API-Key": new_key()})
        assert wrong.status_code == 401

        ok = client.get("/status", headers={"X-API-Key": key})
        assert ok.status_code == 200

    def test_sensitive_groups_rejected_without_key(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, api_key=new_key()))
        probes = [
            ("post", "/crawl", {"prompt": "x"}),
            ("post", "/email-crawl", {"job_id": "x"}),
            ("get", "/emails", None),
            ("get", "/smtp/settings", None),
            ("post", "/smtp/test", {"to_email": "a@b.de"}),
            ("get", "/templates", None),
            ("get", "/results", None),
            ("get", "/config", None),
        ]
        for method, path, body in probes:
            if method == "get":
                response = client.get(path)
            else:
                response = client.post(path, json=body)
            assert response.status_code == 401, f"{method} {path} -> {response.status_code}"

    def test_health_stays_open_with_auth_enabled(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, api_key=new_key()))
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json()["status"] == "healthy"

    def test_docs_and_openapi_stay_open(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, api_key=new_key()))
        assert client.get("/docs").status_code == 200
        assert client.get("/openapi.json").status_code == 200

    def test_preflight_options_not_rejected(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, api_key=new_key()))
        response = client.options(
            "/status",
            headers={
                "Origin": "http://example.com",
                "Access-Control-Request-Method": "GET",
            },
        )
        assert response.status_code != 401

    def test_401_carries_cors_headers(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, api_key=new_key()))
        response = client.get("/status", headers={"Origin": "http://example.com"})
        assert response.status_code == 401
        # allow_credentials=True makes CORSMiddleware echo the specific origin.
        assert response.headers.get("access-control-allow-origin") == "http://example.com"

    def test_key_with_whitespace_is_accepted(self, monkeypatch):
        key = new_key()
        client = TestClient(_build_app(monkeypatch, api_key=f"  {key}  "))
        response = client.get("/status", headers={"X-API-Key": key})
        assert response.status_code == 200


class TestRateLimitEndpoints:
    RATE_LIMIT_ENV = {
        "RATE_LIMIT_ENABLED": "true",
        "RATE_LIMIT_MAX_REQUESTS": "3",
        "RATE_LIMIT_WINDOW_SECONDS": "60",
    }

    def test_rate_limit_disabled_by_default(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch))
        for _ in range(10):
            assert client.get("/status").status_code == 200

    def test_429_after_capacity_with_retry_after(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, rate_limit=self.RATE_LIMIT_ENV))
        for _ in range(3):
            assert client.get("/status").status_code == 200
        limited = client.get("/status")
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1
        assert "detail" in limited.json()

    def test_health_exempt_from_rate_limit(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, rate_limit=self.RATE_LIMIT_ENV))
        for _ in range(5):
            client.get("/status")  # exhaust the bucket
        for _ in range(5):
            assert client.get("/health").status_code == 200

    def test_429_carries_cors_headers(self, monkeypatch):
        client = TestClient(_build_app(monkeypatch, rate_limit=self.RATE_LIMIT_ENV))
        for _ in range(3):
            client.get("/status", headers={"Origin": "http://example.com"})
        limited = client.get("/status", headers={"Origin": "http://example.com"})
        assert limited.status_code == 429
        assert limited.headers.get("access-control-allow-origin") == "http://example.com"

    def test_auth_and_rate_limit_combined(self, monkeypatch):
        # Both protections active. Rate limiting runs in middleware BEFORE the
        # auth dependency, so even rejected (401) requests consume quota.
        key = new_key()
        client = TestClient(
            _build_app(monkeypatch, api_key=key, rate_limit=self.RATE_LIMIT_ENV)
        )
        # Request 1: no key -> 401, consumes the first token.
        assert client.get("/status").status_code == 401
        # Requests 2 and 3: valid key -> 200, consume the remaining tokens.
        assert client.get("/status", headers={"X-API-Key": key}).status_code == 200
        assert client.get("/status", headers={"X-API-Key": key}).status_code == 200
        # Bucket exhausted (3 requests, capacity 3).
        assert client.get("/status", headers={"X-API-Key": key}).status_code == 429
        # The open /health path stays fully available.
        assert client.get("/health").status_code == 200


class TestMiddlewareDirect:
    def test_non_http_scopes_pass_through(self):
        calls = []

        async def inner(scope, receive, send):
            calls.append(scope["type"])

        middleware = RateLimitMiddleware(
            inner, TokenBucketRateLimiter(True, max_requests=1, window_seconds=60)
        )

        async def run():
            await middleware({"type": "lifespan"}, _fail_receive, _fail_send)

        asyncio.run(run())
        assert calls == ["lifespan"]

    def test_options_pass_through_without_consuming_quota(self):
        methods = []

        async def inner(scope, receive, send):
            methods.append(scope["method"])

        limiter = TokenBucketRateLimiter(True, max_requests=1, window_seconds=60)
        middleware = RateLimitMiddleware(inner, limiter)
        scope = _http_scope("OPTIONS", "/status")

        async def run():
            for _ in range(3):
                await middleware(scope, _fail_receive, _fail_send)

        asyncio.run(run())
        assert methods == ["OPTIONS", "OPTIONS", "OPTIONS"]
        # The bucket is untouched, so a real request is still allowed.
        assert limiter.allow("1.2.3.4").allowed is True

    def test_open_path_pass_through_without_consuming_quota(self):
        paths = []

        async def inner(scope, receive, send):
            paths.append(scope["path"])

        limiter = TokenBucketRateLimiter(True, max_requests=1, window_seconds=60)
        middleware = RateLimitMiddleware(inner, limiter)
        scope = _http_scope("GET", "/health")

        async def run():
            for _ in range(3):
                await middleware(scope, _fail_receive, _fail_send)

        asyncio.run(run())
        assert paths == ["/health", "/health", "/health"]
        assert limiter.allow("1.2.3.4").allowed is True