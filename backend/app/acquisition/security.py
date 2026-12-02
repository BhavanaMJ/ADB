"""SSRF protection, URL validation, and bounded streaming download integrity."""

import hashlib
import ipaddress
import socket
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from app.acquisition.exceptions import DownloadIntegrityError, SSRFProtectionError

DnsResolver = Callable[[str, int], list[Any]]

_METADATA_IPS = frozenset({"169.254.169.254", "100.100.100.200", "fd00:ec2::254"})


def _is_forbidden_ip(raw_ip: str) -> bool:
    """Return True if IP is loopback, private, link-local, multicast, reserved, or metadata."""
    try:
        addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return True
    if addr.compressed in _METADATA_IPS:
        return True
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _host_matches_allowlist(hostname: str, allowed_hosts: set[str]) -> bool:
    """Check whether `hostname` matches an explicit allowlisted domain or subdomain."""
    norm = hostname.lower().rstrip(".")
    for allowed in allowed_hosts:
        target = allowed.lower().rstrip(".")
        if norm == target or norm.endswith(f".{target}"):
            return True
    return False


def validate_download_url(
    url: str,
    *,
    allowed_hosts: set[str],
    allow_http: bool = False,
    dns_resolver: DnsResolver = socket.getaddrinfo,
) -> str:
    """Validate URL scheme, host allowlist, and resolved IP addresses against SSRF."""
    if not url or not isinstance(url, str):
        raise SSRFProtectionError("Download URL must be a non-empty string.")
    parsed = urlparse(url.strip())
    scheme = parsed.scheme.lower()
    if scheme != "https" and not (allow_http and scheme == "http"):
        raise SSRFProtectionError(
            f"Unsupported URL scheme {parsed.scheme!r}; HTTPS is required."
        )
    if parsed.username or parsed.password:
        raise SSRFProtectionError("Embedded credentials in download URLs are forbidden.")
    hostname = parsed.hostname
    if not hostname:
        raise SSRFProtectionError(f"Malformed download URL {url!r}: missing hostname.")

    # Block raw IP literals unless explicitly valid public AND allowlisted (never private/metadata).
    try:
        ipaddress.ip_address(hostname)
        if _is_forbidden_ip(hostname):
            raise SSRFProtectionError(f"Forbidden IP destination in URL: {hostname!r}")
    except ValueError:
        pass

    if not _host_matches_allowlist(hostname, allowed_hosts):
        raise SSRFProtectionError(
            f"Host {hostname!r} is not in provider allowlist {sorted(allowed_hosts)}."
        )

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        infos = dns_resolver(hostname, port)
    except OSError as exc:
        raise SSRFProtectionError(f"DNS resolution failed for {hostname!r}: {exc}") from exc

    if not infos:
        raise SSRFProtectionError(f"DNS resolution returned no addresses for {hostname!r}.")

    for info in infos:
        sockaddr = info[4]
        resolved_ip = str(sockaddr[0])
        if _is_forbidden_ip(resolved_ip):
            raise SSRFProtectionError(
                f"Resolved destination {resolved_ip!r} for {hostname!r} is forbidden."
            )

    return url.strip()


@dataclass(frozen=True)
class DownloadedPayload:
    """Verified streaming download result stored in a temporary file."""

    temp_path: Path
    final_url: str
    mime_type: str
    size_bytes: int
    sha256: str


class SafeHttpDownloader:
    """Streams bounded HTTPS downloads with redirect SSRF checks and SHA-256 verification."""

    def __init__(
        self,
        *,
        connect_timeout: float = 5.0,
        read_timeout: float = 15.0,
        total_timeout: float = 30.0,
        max_redirects: int = 3,
        max_bytes: int = 25 * 1024 * 1024,
        user_agent: str = "ADB-DatasetBuilder/0.1",
        dns_resolver: DnsResolver = socket.getaddrinfo,
        client_factory: Callable[..., httpx.Client] | None = None,
    ) -> None:
        self._timeout = httpx.Timeout(
            timeout=total_timeout,
            connect=connect_timeout,
            read=read_timeout,
        )
        self._max_redirects = max_redirects
        self._max_bytes = max_bytes
        self._user_agent = user_agent
        self._dns_resolver = dns_resolver
        self._client_factory = client_factory

    def download_to_temp(
        self,
        url: str,
        *,
        allowed_hosts: set[str],
        allowed_mime_prefixes: tuple[str, ...] = ("image/", "audio/", "application/", "text/"),
        expected_sha256: str | None = None,
        headers: dict[str, str] | None = None,
        allow_http: bool = False,
    ) -> DownloadedPayload:
        """Validate URL and redirects, stream into temp file, and verify size/MIME/SHA-256."""
        current_url = validate_download_url(
            url,
            allowed_hosts=allowed_hosts,
            allow_http=allow_http,
            dns_resolver=self._dns_resolver,
        )
        req_headers = {"User-Agent": self._user_agent, **(headers or {})}
        initial_host = (urlparse(current_url).hostname or "").lower()

        client_ctx = (
            self._client_factory(timeout=self._timeout, follow_redirects=False, verify=True)
            if self._client_factory is not None
            else httpx.Client(timeout=self._timeout, follow_redirects=False, verify=True)
        )

        fd, tmp_name = tempfile.mkstemp(prefix="adb_acq_", suffix=".part")
        tmp_path = Path(tmp_name)
        try:
            with os_fdopen_wb(fd) as out_file, client_ctx as client:
                redirects = 0
                while True:
                    with client.stream("GET", current_url, headers=req_headers) as resp:
                        if resp.status_code in {301, 302, 303, 307, 308}:
                            redirects += 1
                            if redirects > self._max_redirects:
                                raise SSRFProtectionError(
                                    f"Exceeded maximum redirects ({self._max_redirects})."
                                )
                            location = resp.headers.get("Location")
                            if not location:
                                raise SSRFProtectionError("Redirect missing Location header.")
                            next_url = urljoin(current_url, location)
                            next_url = validate_download_url(
                                next_url,
                                allowed_hosts=allowed_hosts,
                                allow_http=allow_http,
                                dns_resolver=self._dns_resolver,
                            )
                            next_host = (urlparse(next_url).hostname or "").lower()
                            if next_host != initial_host:
                                req_headers.pop("Authorization", None)
                            current_url = next_url
                            continue

                        if resp.status_code >= 400:
                            raise DownloadIntegrityError(
                                f"Download failed with HTTP {resp.status_code} for {current_url!r}."
                            )

                        raw_ct = resp.headers.get("Content-Type", "application/octet-stream")
                        mime = raw_ct.split(";", 1)[0].strip().lower()
                        if allowed_mime_prefixes and not any(
                            mime.startswith(p) for p in allowed_mime_prefixes
                        ):
                            raise DownloadIntegrityError(
                                f"Unexpected Content-Type {mime!r} for {current_url!r}."
                            )

                        cl_header = resp.headers.get("Content-Length")
                        if cl_header is not None:
                            try:
                                declared_len = int(cl_header)
                            except ValueError as exc:
                                raise DownloadIntegrityError(
                                    f"Invalid Content-Length header {cl_header!r}."
                                ) from exc
                            if declared_len > self._max_bytes:
                                raise DownloadIntegrityError(
                                    f"Declared Content-Length {declared_len} exceeds limit "
                                    f"{self._max_bytes}."
                                )
                        else:
                            declared_len = None

                        hasher = hashlib.sha256()
                        total_bytes = 0
                        for chunk in resp.iter_bytes(chunk_size=65536):
                            if not chunk:
                                continue
                            total_bytes += len(chunk)
                            if total_bytes > self._max_bytes:
                                raise DownloadIntegrityError(
                                    f"Download exceeded max byte limit ({self._max_bytes})."
                                )
                            hasher.update(chunk)
                            out_file.write(chunk)

                        if declared_len is not None and total_bytes != declared_len:
                            raise DownloadIntegrityError(
                                f"Content-Length mismatch: expected {declared_len}, "
                                f"got {total_bytes}."
                            )

                        digest = hasher.hexdigest()
                        if expected_sha256 and digest.lower() != expected_sha256.lower():
                            raise DownloadIntegrityError(
                                f"Checksum mismatch: expected {expected_sha256}, got {digest}."
                            )

                        return DownloadedPayload(
                            temp_path=tmp_path,
                            final_url=current_url,
                            mime_type=mime,
                            size_bytes=total_bytes,
                            sha256=digest,
                        )
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise


def os_fdopen_wb(fd: int) -> Any:
    """Open an OS file descriptor in binary write mode."""
    import os

    return os.fdopen(fd, "wb")
