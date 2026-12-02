"""Openverse public API source discovery provider."""

from collections.abc import Callable
from typing import Any

import httpx

from app.acquisition.license import classify_license_evidence
from app.acquisition.models import (
    ProviderDescriptor,
    SourceItem,
    SourceSearchRequest,
    SourceSearchResult,
)
from app.acquisition.providers.base import SourceProvider, request_json_with_retries


class OpenverseProvider(SourceProvider):
    """Discovery adapter for the official Openverse v1 API."""

    provider_id = "openverse"
    display_name = "Openverse"

    def __init__(
        self,
        *,
        base_url: str = "https://api.openverse.org/v1",
        api_key: str = "",
        user_agent: str = "ADB-DatasetBuilder/0.1",
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        allowed_hosts: set[str] | None = None,
        client_factory: Callable[..., httpx.Client] | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key.strip()
        self._user_agent = user_agent
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._allowed_hosts = allowed_hosts or {
            "api.openverse.org",
            "upload.wikimedia.org",
            "live.staticflickr.com",
            "images.unsplash.com",
            "cdn.pixabay.com",
        }
        self._client_factory = client_factory

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            supported_media_types=["image", "audio"],
            supports_license_filter=True,
            requires_credentials=False,
            allowed_download_hosts=sorted(self._allowed_hosts),
        )

    def allowed_download_hosts(self) -> set[str]:
        return set(self._allowed_hosts)

    def search(self, request: SourceSearchRequest) -> SourceSearchResult:
        media_kind = "audio" if (request.media_type or "").lower() == "audio" else "images"
        endpoint = f"{self._base_url}/{media_kind}/"
        params: dict[str, Any] = {
            "q": request.query,
            "page": request.page,
            "page_size": request.page_size,
        }
        if request.license_filter:
            params["license"] = request.license_filter

        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        client_ctx = (
            self._client_factory(timeout=self._timeout)
            if self._client_factory is not None
            else httpx.Client(timeout=self._timeout)
        )
        with client_ctx as client:
            payload = request_json_with_retries(
                client=client,
                url=endpoint,
                params=params,
                headers=headers,
                max_retries=self._max_retries,
            )

        raw_results = payload.get("results")
        if not isinstance(raw_results, list):
            raw_results = []

        items: list[SourceItem] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue
            item_id = str(entry.get("id") or "").strip()
            media_url = str(entry.get("url") or "").strip() or None
            if not item_id:
                continue

            reported_license = entry.get("license")
            license_version = entry.get("license_version")
            full_license = (
                f"{reported_license}-{license_version}"
                if reported_license and license_version
                else (str(reported_license) if reported_license else None)
            )
            license_evidence = classify_license_evidence(
                reported_license_id=full_license,
                reported_license_url=entry.get("license_url"),
                attribution_text=entry.get("attribution"),
            )
            items.append(
                SourceItem(
                    provider=self.provider_id,
                    provider_item_id=item_id,
                    title=str(entry.get("title") or f"Openverse item {item_id}"),
                    creator=str(entry["creator"]).strip() if entry.get("creator") else None,
                    description=None,
                    source_page_url=entry.get("foreign_landing_url"),
                    original_media_url=media_url,
                    thumbnail_url=entry.get("thumbnail"),
                    media_type="audio" if media_kind == "audio" else "image",
                    mime_type=entry.get("filetype"),
                    file_size_bytes=entry.get("filesize"),
                    license_evidence=license_evidence,
                    source_metadata={
                        "source": entry.get("source"),
                        "category": entry.get("category"),
                        "provider": entry.get("provider"),
                        "width": entry.get("width"),
                        "height": entry.get("height"),
                        "license": entry.get("license"),
                        "license_version": entry.get("license_version"),
                    },
                )
            )

        total_raw = payload.get("result_count")
        total_results = int(total_raw) if isinstance(total_raw, int) else None
        return SourceSearchResult(
            provider=self.provider_id,
            query=request.query,
            page=request.page,
            page_size=request.page_size,
            total_results=total_results,
            items=items,
        )

