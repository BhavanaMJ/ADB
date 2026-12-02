"""Configurable API rate limiting with in-memory (local) and Redis (shared) backends."""

import hashlib
import importlib
import ipaddress
import math
import threading
import time
from abc import ABC, abstractmethod
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings


class RateLimitBackendError(Exception):
    """Raised when the configured shared rate-limit backend is unavailable."""


@dataclass(frozen=True)
class RateLimitDecision:
    """Result of evaluating a rate-limit bucket."""

    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


class RateLimitBackend(ABC):
    """Abstract rate-limiter backend contract."""

    @abstractmethod
    def check_and_consume(
        self, key: str, *, limit: int, window_seconds: int
    ) -> RateLimitDecision:
        """Evaluate and consume one token from `key`."""


class InMemoryRateLimiter(RateLimitBackend):
    """Single-process sliding-window rate limiter for local development."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check_and_consume(
        self, key: str, *, limit: int, window_seconds: int
    ) -> RateLimitDecision:
        now = time.monotonic()
        cutoff = now - float(window_seconds)
        with self._lock:
            q = self._buckets[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                oldest = q[0]
                retry_after = max(1, math.ceil((oldest + float(window_seconds)) - now))
                return RateLimitDecision(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    retry_after_seconds=retry_after,
                )
            q.append(now)
            remaining = max(0, limit - len(q))
            return RateLimitDecision(
                allowed=True,
                limit=limit,
                remaining=remaining,
                retry_after_seconds=0,
            )


class RedisRateLimiter(RateLimitBackend):
    """Shared Redis-backed fixed-window rate limiter for multi-instance deployments."""

    _LUA_INCR_EXPIRE = """
    local current = redis.call("INCR", KEYS[1])
    if current == 1 then
        redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
    end
    local ttl = redis.call("TTL", KEYS[1])
    return {current, ttl}
    """

    def __init__(self, *, redis_url: str, client: Any | None = None) -> None:
        if client is not None:
            self._client = client
        else:
            if not redis_url.strip():
                raise RateLimitBackendError("Redis URL is required for RedisRateLimiter.")
            try:
                redis_mod = importlib.import_module("redis")
            except ImportError as exc:
                raise RateLimitBackendError(
                    "Redis rate limiting requires optional 'redis' package. "
                    "Install with: pip install 'adb-backend[redis]'"
                ) from exc
            self._client = redis_mod.Redis.from_url(redis_url, decode_responses=True)

    def check_and_consume(
        self, key: str, *, limit: int, window_seconds: int
    ) -> RateLimitDecision:
        window_id = int(time.time() // window_seconds)
        redis_key = f"adb:rl:{key}:{window_id}"
        try:
            res = self._client.eval(self._LUA_INCR_EXPIRE, 1, redis_key, window_seconds)
            count = int(res[0])
            ttl = int(res[1])
        except Exception as exc:
            raise RateLimitBackendError(f"Redis rate-limit backend error: {exc}") from exc

        if count > limit:
            retry_after = max(1, ttl if ttl > 0 else window_seconds)
            return RateLimitDecision(
                allowed=False,
                limit=limit,
                remaining=0,
                retry_after_seconds=retry_after,
            )
        return RateLimitDecision(
            allowed=True,
            limit=limit,
            remaining=max(0, limit - count),
            retry_after_seconds=0,
        )


_EXCLUDED_PATHS = frozenset(
    {
        "/health",
        "/ready",
        "/metrics",
        "/api/v1/health",
        "/api/v1/ready",
        "/api/v1/metrics",
    }
)


def classify_rate_limit_bucket(path: str, settings: Settings) -> tuple[str, int] | None:
    """Return `(bucket_name, limit)` for a request path, or `None` if excluded."""
    normalized = path.rstrip("/") or "/"
    if normalized in _EXCLUDED_PATHS:
        return None
    if normalized.startswith("/api/v1/llm"):
        return "llm", settings.rate_limit_llm_requests
    if (
        normalized.startswith("/api/v1/workflows")
        or "/workflows" in normalized
    ):
        return "workflow", settings.rate_limit_workflow_requests
    if (
        normalized.startswith("/api/v1/artifacts")
        or "/export" in normalized
        or "/review-package" in normalized
    ):
        return "artifact", settings.rate_limit_artifact_requests
    return "default", settings.rate_limit_default_requests


def _parse_trusted_networks(
    trusted_proxy_hosts: str,
) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """Parse comma-separated trusted proxy IPs or CIDRs, ignoring malformed entries."""
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in trusted_proxy_hosts.split(","):
        token = raw.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            continue
    return networks


def _is_trusted_ip(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
    trusted_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> bool:
    return any(addr in net for net in trusted_networks)


def resolve_client_ip(
    *,
    client_host: str | None,
    forwarded_for: str | None,
    trusted_proxy_hosts: str,
) -> str:
    """Resolve client IP safely by walking X-Forwarded-For right-to-left past trusted proxies."""
    if not client_host:
        return "unknown"
    try:
        peer_ip = ipaddress.ip_address(client_host.strip())
    except ValueError:
        return client_host.strip() or "unknown"

    trusted_networks = _parse_trusted_networks(trusted_proxy_hosts)
    if not trusted_networks or not _is_trusted_ip(peer_ip, trusted_networks):
        return peer_ip.compressed

    if not forwarded_for or not forwarded_for.strip():
        return peer_ip.compressed

    for entry in reversed(forwarded_for.split(",")):
        candidate = entry.strip()
        if not candidate:
            return peer_ip.compressed
        try:
            addr = ipaddress.ip_address(candidate)
        except ValueError:
            return peer_ip.compressed
        if not _is_trusted_ip(addr, trusted_networks):
            return addr.compressed

    return peer_ip.compressed


def derive_client_key_hash(
    *,
    client_host: str | None,
    forwarded_for: str | None,
    trusted_proxy_hosts: str,
) -> str:
    """Derive a non-sensitive hashed client identifier for rate limiting."""
    resolved = resolve_client_ip(
        client_host=client_host,
        forwarded_for=forwarded_for,
        trusted_proxy_hosts=trusted_proxy_hosts,
    )
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def build_rate_limiter(settings: Settings) -> RateLimitBackend | None:
    """Construct configured RateLimitBackend, or None if rate limiting is disabled."""
    if not settings.rate_limit_enabled:
        return None
    if settings.rate_limit_backend == "redis":
        return RedisRateLimiter(redis_url=settings.redis_url)
    return InMemoryRateLimiter()

