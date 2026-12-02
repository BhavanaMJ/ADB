"""Abstract source provider interface and shared HTTP retry helper."""

import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any

import httpx

from app.acquisition.exceptions import (
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from app.acquisition.models import (
    ProviderDescriptor,
    SourceSearchRequest,
    SourceSearchResult,
)


class SourceProvider(ABC):
    """Provider-independent contract for source discovery."""

    provider_id: str
    display_name: str

    @abstractmethod
    def descriptor(self) -> ProviderDescriptor:
        """Return public metadata and capabilities for this provider."""

    @abstractmethod
    def allowed_download_hosts(self) -> set[str]:
        """Return explicit allowlist of hostnames permitted for media downloads."""

    @abstractmethod
    def search(self, request: SourceSearchRequest) -> SourceSearchResult:
        """Execute a bounded metadata search without downloading original media."""


def request_json_with_retries(
    *,
    client: httpx.Client,
    url: str,
    params: dict[str, Any],
    headers: dict[str, str],
    max_retries: int = 2,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Execute GET JSON request with bounded retries for transient 429/5xx/network errors."""
    attempt = 0
    while True:
        try:
            resp = client.get(url, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            if attempt < max_retries:
                attempt += 1
                sleep_fn(min(1.0, 0.1 * (2 ** (attempt - 1))))
                continue
            raise ProviderUnavailableError(f"Provider request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            if attempt < max_retries:
                attempt += 1
                sleep_fn(min(1.0, 0.1 * (2 ** (attempt - 1))))
                continue
            raise ProviderUnavailableError(f"Provider transport error: {exc}") from exc

        if resp.status_code == 429:
            if attempt < max_retries:
                attempt += 1
                retry_raw = resp.headers.get("Retry-After")
                try:
                    delay = min(2.0, max(0.05, float(retry_raw))) if retry_raw else 0.2
                except ValueError:
                    delay = 0.2
                sleep_fn(delay)
                continue
            raise ProviderRateLimitError("Provider rate limit exceeded (HTTP 429).")

        if resp.status_code >= 500:
            if attempt < max_retries:
                attempt += 1
                sleep_fn(min(1.0, 0.1 * (2 ** (attempt - 1))))
                continue
            raise ProviderUnavailableError(
                f"Provider returned transient HTTP {resp.status_code}."
            )

        if resp.status_code >= 400:
            raise ProviderError(f"Provider rejected request with HTTP {resp.status_code}.")

        try:
            data = resp.json()
        except ValueError as exc:
            raise ProviderError(f"Provider returned invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            raise ProviderError("Provider returned unexpected non-object JSON payload.")
        return data

