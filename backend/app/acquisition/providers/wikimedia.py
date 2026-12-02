"""Wikimedia Commons MediaWiki API source discovery provider."""

import re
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

_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = _HTML_TAG_RE.sub("", raw).strip()
    return cleaned or None


def _extmeta_value(extmeta: dict[str, Any], key: str) -> str | None:
    entry = extmeta.get(key)
    if isinstance(entry, dict):
        return _strip_html(entry.get("value"))
    return None


class WikimediaCommonsProvider(SourceProvider):
    """Discovery adapter for the official Wikimedia Commons MediaWiki API."""

    provider_id = "wikimedia"
    display_name = "Wikimedia Commons"

    def __init__(
        self,
        *,
        api_url: str = "https://commons.wikimedia.org/w/api.php",
        user_agent: str = "ADB-DatasetBuilder/0.1 (local-first)",
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        allowed_hosts: set[str] | None = None,
        client_factory: Callable[..., httpx.Client] | None = None,
    ) -> None:
        self._api_url = api_url
        self._user_agent = user_agent
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._allowed_hosts = allowed_hosts or {
            "commons.wikimedia.org",
            "upload.wikimedia.org",
        }
        self._client_factory = client_factory

    def descriptor(self) -> ProviderDescriptor:
        return ProviderDescriptor(
            provider_id=self.provider_id,
            display_name=self.display_name,
            supported_media_types=["image", "audio", "video", "document"],
            supports_license_filter=False,
            requires_credentials=False,
            allowed_download_hosts=sorted(self._allowed_hosts),
        )

    def allowed_download_hosts(self) -> set[str]:
        return set(self._allowed_hosts)

    def search(self, request: SourceSearchRequest) -> SourceSearchResult:
        offset = (request.page - 1) * request.page_size
        params: dict[str, Any] = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrnamespace": 6,
            "gsrsearch": request.query,
            "gsrlimit": request.page_size,
            "gsroffset": offset,
            "prop": "imageinfo",
            "iiprop": "url|mime|size|sha1|extmetadata|user",
            "iiurlwidth": 320,
        }
        headers = {"User-Agent": self._user_agent, "Accept": "application/json"}
        client_ctx = (
            self._client_factory(timeout=self._timeout)
            if self._client_factory is not None
            else httpx.Client(timeout=self._timeout)
        )
        with client_ctx as client:
            payload = request_json_with_retries(
                client=client,
                url=self._api_url,
                params=params,
                headers=headers,
                max_retries=self._max_retries,
            )

        query_obj = payload.get("query") or {}
        pages = query_obj.get("pages") if isinstance(query_obj, dict) else None
        if not isinstance(pages, dict):
            pages = {}

        items: list[SourceItem] = []
        for page_key, page_val in pages.items():
            if not isinstance(page_val, dict):
                continue
            page_id = str(page_val.get("pageid") or page_key).strip()
            title = str(page_val.get("title") or f"File:{page_id}")
            ii_list = page_val.get("imageinfo")
            info = ii_list[0] if isinstance(ii_list, list) and ii_list else {}
            if not isinstance(info, dict):
                info = {}

            extmeta = info.get("extmetadata")
            if not isinstance(extmeta, dict):
                extmeta = {}

            mime = str(info.get("mime") or "").lower() or None
            media_type = "unknown"
            if mime:
                if mime.startswith("image/"):
                    media_type = "image"
                elif mime.startswith("audio/"):
                    media_type = "audio"
                elif mime.startswith("video/"):
                    media_type = "video"
                else:
                    media_type = "document"

            if request.media_type and media_type != request.media_type.lower():
                continue

            creator = _extmeta_value(extmeta, "Artist") or (
                str(info["user"]).strip() if info.get("user") else None
            )
            license_id = _extmeta_value(extmeta, "LicenseShortName")
            license_url = _extmeta_value(extmeta, "LicenseUrl")
            attribution = _extmeta_value(extmeta, "Attribution") or _extmeta_value(
                extmeta, "Credit"
            )
            description = _extmeta_value(extmeta, "ImageDescription")

            license_evidence = classify_license_evidence(
                reported_license_id=license_id,
                reported_license_url=license_url,
                attribution_text=attribution,
            )

            items.append(
                SourceItem(
                    provider=self.provider_id,
                    provider_item_id=page_id,
                    title=title,
                    creator=creator,
                    description=description,
                    source_page_url=info.get("descriptionurl"),
                    original_media_url=info.get("url"),
                    thumbnail_url=info.get("thumburl"),
                    media_type=media_type,
                    mime_type=mime,
                    file_size_bytes=info.get("size"),
                    license_evidence=license_evidence,
                    source_metadata={
                        "pageid": page_id,
                        "sha1": info.get("sha1"),
                        "user": info.get("user"),
                        "license_short_name": license_id,
                        "usage_terms": _extmeta_value(extmeta, "UsageTerms"),
                    },
                )
            )

        return SourceSearchResult(
            provider=self.provider_id,
            query=request.query,
            page=request.page,
            page_size=request.page_size,
            total_results=None,
            items=items,
        )

