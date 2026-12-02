"""Low-cardinality Prometheus metrics for HTTP, workflows, worker, and storage."""

import importlib
from typing import Any


class _MetricsStore:
    """Thread-safe Prometheus metric registry with optional prometheus_client."""

    def __init__(self) -> None:
        self._enabled = False
        self._registry: Any = None
        self._generate_latest: Any = None
        self._content_type = "text/plain; version=0.0.4; charset=utf-8"
        self._http_requests: Any = None
        self._http_latency: Any = None
        self._workflows_total: Any = None
        self._worker_failures: Any = None
        self._storage_failures: Any = None
        self._init_prometheus()

    def _init_prometheus(self) -> None:
        try:
            prom = importlib.import_module("prometheus_client")
        except ImportError:
            return
        self._registry = prom.CollectorRegistry()
        self._generate_latest = prom.generate_latest
        self._content_type = str(prom.CONTENT_TYPE_LATEST)
        self._http_requests = prom.Counter(
            "adb_http_requests_total",
            "Total HTTP requests by method, route template, and status class.",
            ["method", "route", "status_class"],
            registry=self._registry,
        )
        self._http_latency = prom.Histogram(
            "adb_http_request_duration_seconds",
            "HTTP request latency in seconds by method and route template.",
            ["method", "route"],
            registry=self._registry,
        )
        self._workflows_total = prom.Counter(
            "adb_workflows_total",
            "Workflow execution counts by outcome.",
            ["outcome"],
            registry=self._registry,
        )
        self._worker_failures = prom.Counter(
            "adb_worker_failures_total",
            "Worker execution failures by coarse reason.",
            ["reason"],
            registry=self._registry,
        )
        self._storage_failures = prom.Counter(
            "adb_storage_failures_total",
            "Storage operation failures by provider and operation.",
            ["provider", "operation"],
            registry=self._registry,
        )
        self._enabled = True

    @property
    def is_available(self) -> bool:
        return self._enabled

    def record_http_request(
        self, *, method: str, route: str, status_code: int, duration_seconds: float
    ) -> None:
        if not self._enabled:
            return
        status_class = f"{status_code // 100}xx"
        self._http_requests.labels(method=method, route=route, status_class=status_class).inc()
        self._http_latency.labels(method=method, route=route).observe(max(0.0, duration_seconds))

    def record_workflow_outcome(self, outcome: str) -> None:
        if self._enabled:
            self._workflows_total.labels(outcome=outcome).inc()

    def record_worker_failure(self, reason: str) -> None:
        if self._enabled:
            self._worker_failures.labels(reason=reason).inc()

    def record_storage_failure(self, *, provider: str, operation: str) -> None:
        if self._enabled:
            self._storage_failures.labels(provider=provider, operation=operation).inc()

    def render(self) -> tuple[bytes, str]:
        if not self._enabled or self._generate_latest is None:
            return b"# prometheus_client not installed\n", self._content_type
        return bytes(self._generate_latest(self._registry)), self._content_type


_METRICS = _MetricsStore()


def record_http_request(
    *, method: str, route: str, status_code: int, duration_seconds: float
) -> None:
    """Record low-cardinality HTTP request count and duration."""
    _METRICS.record_http_request(
        method=method,
        route=route,
        status_code=status_code,
        duration_seconds=duration_seconds,
    )


def record_workflow_outcome(outcome: str) -> None:
    """Record coarse workflow outcome metric."""
    _METRICS.record_workflow_outcome(outcome)


def record_worker_failure(reason: str) -> None:
    """Record coarse worker failure metric."""
    _METRICS.record_worker_failure(reason)


def record_storage_failure(*, provider: str, operation: str) -> None:
    """Record coarse storage failure metric."""
    _METRICS.record_storage_failure(provider=provider, operation=operation)


def is_metrics_available() -> bool:
    """Return True if optional prometheus_client is installed and initialized."""
    return _METRICS.is_available


def render_prometheus_metrics() -> tuple[bytes, str]:
    """Render Prometheus exposition bytes and content-type."""
    if not _METRICS.is_available:
        raise RuntimeError("prometheus_client is not installed")
    return _METRICS.render()

