"""SSRF protection, DNS-pinned HTTPS transport, and bounded streaming integrity."""

import contextlib
import hashlib
import ipaddress
import os
import queue
import socket
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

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


@dataclass(frozen=True)
class ValidatedDestination:
    """Validated URL paired with its DNS-pinned public IP and original hostname."""

    url: str
    scheme: str
    hostname: str
    port: int
    pinned_ip: str
    host_header: str
    pinned_url: str


def _resolve_dns_bounded(
    hostname: str,
    port: int,
    *,
    dns_resolver: DnsResolver,
    timeout_seconds: float,
) -> list[Any]:
    """Resolve DNS on a daemon thread bounded by ``timeout_seconds``."""
    if timeout_seconds <= 0:
        raise DownloadIntegrityError("Download exceeded total wall-clock deadline before DNS.")

    result_box: list[list[Any]] = []
    error_box: list[BaseException] = []
    done = threading.Event()

    def _worker() -> None:
        try:
            result_box.append(dns_resolver(hostname, port))
        except BaseException as exc:  # noqa: BLE001
            error_box.append(exc)
        finally:
            done.set()

    thread = threading.Thread(target=_worker, name="adb-dns-resolve", daemon=True)
    thread.start()
    if not done.wait(timeout=timeout_seconds):
        raise SSRFProtectionError(
            f"DNS resolution timed out for {hostname!r} after {timeout_seconds:.3f}s."
        )
    if error_box:
        exc = error_box[0]
        if isinstance(exc, OSError):
            raise SSRFProtectionError(f"DNS resolution failed for {hostname!r}: {exc}") from exc
        raise exc
    return result_box[0] if result_box else []


def _build_pinned_url(url: str, *, pinned_ip: str, port: int, scheme: str) -> str:
    """Rewrite URL authority to connect directly to `pinned_ip` without a second DNS lookup."""
    parsed = urlparse(url)
    addr = ipaddress.ip_address(pinned_ip.split("%", 1)[0])
    ip_host = f"[{addr.compressed}]" if addr.version == 6 else addr.compressed
    default_port = 443 if scheme == "https" else 80
    netloc = ip_host if port == default_port and parsed.port is None else f"{ip_host}:{port}"
    return urlunparse(parsed._replace(netloc=netloc))


def validate_download_url(
    url: str,
    *,
    allowed_hosts: set[str],
    allow_http: bool = False,
    dns_resolver: DnsResolver = socket.getaddrinfo,
    dns_timeout_seconds: float = 5.0,
) -> ValidatedDestination:
    """Validate URL scheme, host allowlist, and resolve DNS into a pinned public IP.

    DNS resolution is bounded by ``dns_timeout_seconds`` via a daemon thread wait because
    OS ``socket.getaddrinfo`` cannot be cancelled mid-call in C.
    """
    if not url or not isinstance(url, str):
        raise SSRFProtectionError("Download URL must be a non-empty string.")
    clean_url = url.strip()
    parsed = urlparse(clean_url)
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

    # Block raw IP literals if forbidden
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

    default_port = 443 if scheme == "https" else 80
    port = parsed.port or default_port
    infos = _resolve_dns_bounded(
        hostname,
        port,
        dns_resolver=dns_resolver,
        timeout_seconds=dns_timeout_seconds,
    )

    if not infos:
        raise SSRFProtectionError(f"DNS resolution returned no addresses for {hostname!r}.")

    validated_ips: list[str] = []
    for info in infos:
        sockaddr = info[4]
        resolved_ip = str(sockaddr[0]).split("%", 1)[0]
        if _is_forbidden_ip(resolved_ip):
            raise SSRFProtectionError(
                f"Resolved destination {resolved_ip!r} for {hostname!r} is forbidden."
            )
        validated_ips.append(ipaddress.ip_address(resolved_ip).compressed)

    pinned_ip = validated_ips[0]
    host_header = hostname if parsed.port is None else f"{hostname}:{port}"
    pinned_url = _build_pinned_url(clean_url, pinned_ip=pinned_ip, port=port, scheme=scheme)
    return ValidatedDestination(
        url=clean_url,
        scheme=scheme,
        hostname=hostname,
        port=port,
        pinned_ip=pinned_ip,
        host_header=host_header,
        pinned_url=pinned_url,
    )


@dataclass(frozen=True)
class DownloadedPayload:
    """Verified streaming download result stored in a temporary file."""

    temp_path: Path
    final_url: str
    pinned_ip: str
    mime_type: str
    size_bytes: int
    sha256: str


def _iter_bytes_with_deadline(
    resp: httpx.Response,
    *,
    deadline: float,
    clock: Callable[[], float],
    total_timeout: float,
    chunk_size: int = 65536,
) -> Any:
    """Yield response bytes while enforcing an absolute wall-clock deadline across blocked reads."""
    chunk_q: queue.Queue[tuple[bytes | None, BaseException | None]] = queue.Queue(maxsize=4)
    stop_event = threading.Event()

    def _reader() -> None:
        try:
            for chunk in resp.iter_bytes(chunk_size=chunk_size):
                if stop_event.is_set():
                    return
                while not stop_event.is_set():
                    try:
                        chunk_q.put((chunk, None), timeout=0.05)
                        break
                    except queue.Full:
                        continue
            if not stop_event.is_set():
                chunk_q.put((None, None), timeout=0.05)
        except BaseException as exc:  # noqa: BLE001
            if not stop_event.is_set():
                with contextlib.suppress(queue.Full):
                    chunk_q.put((None, exc), timeout=0.05)

    reader_thread = threading.Thread(target=_reader, name="adb-stream-reader", daemon=True)
    reader_thread.start()
    try:
        while True:
            remaining = deadline - clock()
            if remaining <= 0:
                raise DownloadIntegrityError(
                    f"Download exceeded total wall-clock deadline ({total_timeout}s)."
                )
            try:
                chunk, err = chunk_q.get(timeout=remaining)
            except queue.Empty as exc:
                raise DownloadIntegrityError(
                    f"Download exceeded total wall-clock deadline ({total_timeout}s)."
                ) from exc
            if err is not None:
                if isinstance(err, httpx.TimeoutException):
                    raise DownloadIntegrityError(
                        f"Download exceeded total wall-clock deadline ({total_timeout}s)."
                    ) from err
                raise err
            if chunk is None:
                break
            if clock() >= deadline:
                raise DownloadIntegrityError(
                    f"Download exceeded total wall-clock deadline ({total_timeout}s)."
                )
            yield chunk
    finally:
        stop_event.set()


class SafeHttpDownloader:
    """Streams bounded HTTPS downloads with DNS-pinned connections and wall-clock deadlines."""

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
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._connect_timeout = connect_timeout
        self._read_timeout = read_timeout
        self._total_timeout = total_timeout
        self._max_redirects = max_redirects
        self._max_bytes = max_bytes
        self._user_agent = user_agent
        self._dns_resolver = dns_resolver
        self._client_factory = client_factory
        self._clock = clock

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
        """Validate URL and redirects, pin DNS IP, stream into temp file, and verify.

        One absolute monotonic ``deadline`` governs all network hops, headers, and body
        reads. DNS resolution is bounded by ``min(connect_timeout, remaining_deadline)``
        via a daemon thread wait because OS ``getaddrinfo`` cannot be cancelled in C.
        """
        deadline = self._clock() + self._total_timeout
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise DownloadIntegrityError(
                f"Download exceeded total wall-clock deadline ({self._total_timeout}s)."
            )
        dest = validate_download_url(
            url,
            allowed_hosts=allowed_hosts,
            allow_http=allow_http,
            dns_resolver=self._dns_resolver,
            dns_timeout_seconds=min(self._connect_timeout, remaining),
        )
        req_headers = {"User-Agent": self._user_agent, **(headers or {})}
        initial_host = dest.hostname.lower()

        init_remaining = max(0.001, deadline - self._clock())
        timeout = httpx.Timeout(
            timeout=init_remaining,
            connect=min(self._connect_timeout, init_remaining),
            read=min(self._read_timeout, init_remaining),
            write=min(self._connect_timeout, init_remaining),
            pool=min(self._connect_timeout, init_remaining),
        )
        client_ctx = (
            self._client_factory(timeout=timeout, follow_redirects=False, verify=True)
            if self._client_factory is not None
            else httpx.Client(timeout=timeout, follow_redirects=False, verify=True)
        )

        fd, tmp_name = tempfile.mkstemp(prefix="adb_acq_", suffix=".part")
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as out_file, client_ctx as client:
                redirects = 0
                while True:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        raise DownloadIntegrityError(
                            f"Download exceeded total wall-clock deadline ({self._total_timeout}s)."
                        )

                    hop_timeout = httpx.Timeout(
                        timeout=remaining,
                        connect=min(self._connect_timeout, remaining),
                        read=min(self._read_timeout, remaining),
                        write=min(self._connect_timeout, remaining),
                        pool=min(self._connect_timeout, remaining),
                    )
                    hop_headers = {**req_headers, "Host": dest.host_header}
                    extensions: dict[str, Any] = {"sni_hostname": dest.hostname}

                    try:
                        with client.stream(
                            "GET",
                            dest.pinned_url,
                            headers=hop_headers,
                            extensions=extensions,
                            timeout=hop_timeout,
                        ) as resp:
                            if resp.status_code in {301, 302, 303, 307, 308}:
                                redirects += 1
                                if redirects > self._max_redirects:
                                    raise SSRFProtectionError(
                                        f"Exceeded maximum redirects ({self._max_redirects})."
                                    )
                                location = resp.headers.get("Location")
                                if not location:
                                    raise SSRFProtectionError("Redirect missing Location header.")
                                next_raw_url = urljoin(dest.url, location)
                                remaining = deadline - self._clock()
                                if remaining <= 0:
                                    raise DownloadIntegrityError(
                                        "Download exceeded total wall-clock deadline "
                                        f"({self._total_timeout}s)."
                                    )
                                dest = validate_download_url(
                                    next_raw_url,
                                    allowed_hosts=allowed_hosts,
                                    allow_http=allow_http,
                                    dns_resolver=self._dns_resolver,
                                    dns_timeout_seconds=min(self._connect_timeout, remaining),
                                )
                                if dest.hostname.lower() != initial_host:
                                    req_headers.pop("Authorization", None)
                                continue

                            if resp.status_code >= 400:
                                raise DownloadIntegrityError(
                                    f"Download failed with HTTP {resp.status_code} "
                                    f"for {dest.url!r}."
                                )

                            raw_ct = resp.headers.get("Content-Type", "application/octet-stream")
                            mime = raw_ct.split(";", 1)[0].strip().lower()
                            if allowed_mime_prefixes and not any(
                                mime.startswith(p) for p in allowed_mime_prefixes
                            ):
                                raise DownloadIntegrityError(
                                    f"Unexpected Content-Type {mime!r} for {dest.url!r}."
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
                            for chunk in _iter_bytes_with_deadline(
                                resp,
                                deadline=deadline,
                                clock=self._clock,
                                total_timeout=self._total_timeout,
                                chunk_size=65536,
                            ):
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
                                    f"Checksum mismatch: expected {expected_sha256}, "
                                    f"got {digest}."
                                )

                            return DownloadedPayload(
                                temp_path=tmp_path,
                                final_url=dest.url,
                                pinned_ip=dest.pinned_ip,
                                mime_type=mime,
                                size_bytes=total_bytes,
                                sha256=digest,
                            )
                    except httpx.TimeoutException as exc:
                        raise DownloadIntegrityError(
                            f"Download exceeded total wall-clock deadline ({self._total_timeout}s)."
                        ) from exc
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
