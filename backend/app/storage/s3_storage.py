"""Optional S3-compatible object storage backend (AWS S3 / MinIO)."""

import contextlib
import hashlib
import importlib
import io
import json
import uuid
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

from app.storage.base import FileMetadata, StorageBackend, StorageUsage, WorkspaceInfo
from app.storage.exceptions import (
    FileAlreadyExistsError,
    FileNotFoundStorageError,
    PathTraversalError,
    StorageError,
    StoragePermissionError,
    WorkspaceDeletionNotConfirmedError,
)
from app.storage.local_storage import PROJECT_WORKSPACE_DIRS
from app.storage.path_manager import validate_slug

_CHUNK_SIZE = 65536


def _normalize_relative_path(relative_path: str) -> str:
    """Validate and normalize a relative POSIX key path inside a project prefix."""
    raw = relative_path.strip()
    if not raw or raw == ".":
        return ""
    if "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise PathTraversalError(f"Unsafe relative storage path: {relative_path!r}")
    parts = PurePosixPath(raw).parts
    if any(part in ("", ".", "..") for part in parts):
        raise PathTraversalError(f"Path traversal is not allowed: {relative_path!r}")
    return "/".join(parts)


def _error_code_and_status(exc: Exception) -> tuple[str, int | None]:
    """Extract S3/botocore error code and HTTP status code if available."""
    resp = getattr(exc, "response", None)
    if isinstance(resp, dict):
        err = resp.get("Error", {})
        meta = resp.get("ResponseMetadata", {})
        code = str(err.get("Code", ""))
        status = meta.get("HTTPStatusCode")
        return code, int(status) if isinstance(status, int) else None
    return "", None


def _map_s3_error(exc: Exception, *, context: str) -> StorageError:
    """Map botocore/S3 exceptions into typed StorageError subclasses."""
    if isinstance(exc, StorageError):
        return exc
    code, status = _error_code_and_status(exc)
    if code in {"NoSuchKey", "404", "NotFound", "NoSuchBucket"} or status == 404:
        return FileNotFoundStorageError(f"Object not found ({context}): {code or exc}")
    if (
        code in {"AccessDenied", "403", "Forbidden", "InvalidAccessKeyId", "SignatureDoesNotMatch"}
        or status == 403
    ):
        return StoragePermissionError(
            f"Storage permission/credential error ({context}): {code or exc}"
        )
    if code in {"PreconditionFailed", "412", "ConditionalRequestConflict", "409"} or status in {
        409,
        412,
    }:
        return FileAlreadyExistsError(f"Object already exists ({context})")
    return StorageError(f"S3 storage error ({context}): {exc}")


class S3Storage(StorageBackend):
    """S3-compatible object storage adapter supporting AWS S3 and MinIO."""

    def __init__(
        self,
        *,
        bucket: str,
        endpoint_url: str = "",
        region: str = "us-east-1",
        prefix: str = "adb",
        use_ssl: bool = True,
        verify_ssl: bool = True,
        client: Any | None = None,
    ) -> None:
        if not bucket.strip():
            raise StorageError("S3Storage requires a non-empty bucket name.")
        self._bucket = bucket.strip()
        self._endpoint_url = endpoint_url.strip() or None
        self._region = region.strip() or "us-east-1"
        self._prefix = prefix.strip().strip("/")
        self._use_ssl = use_ssl
        self._verify_ssl = verify_ssl
        self._client = client if client is not None else self._build_client()

    def _build_client(self) -> Any:
        try:
            boto3 = importlib.import_module("boto3")
        except ImportError as exc:
            raise StorageError(
                "S3 storage requires optional 'boto3' package. "
                "Install with: pip install 'adb-backend[s3]'"
            ) from exc

        kwargs: dict[str, Any] = {
            "region_name": self._region,
            "use_ssl": self._use_ssl,
            "verify": self._verify_ssl,
        }
        if self._endpoint_url:
            kwargs["endpoint_url"] = self._endpoint_url
        return boto3.client("s3", **kwargs)

    @property
    def bucket(self) -> str:
        """Return configured S3 bucket name."""
        return self._bucket

    def _project_prefix(self, project_slug: str) -> str:
        slug = validate_slug(project_slug)
        return f"{self._prefix}/{slug}/" if self._prefix else f"{slug}/"

    def _archive_prefix(self, project_slug: str) -> str:
        slug = validate_slug(project_slug)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        suffix = uuid.uuid4().hex[:8]
        base = f"{self._prefix}/_archived" if self._prefix else "_archived"
        return f"{base}/{slug}__{stamp}_{suffix}/"

    def _object_key(self, project_slug: str, relative_path: str) -> str:
        rel = _normalize_relative_path(relative_path)
        if not rel:
            raise PathTraversalError("Relative file path cannot be empty.")
        return f"{self._project_prefix(project_slug)}{rel}"

    def check_connectivity(self) -> None:
        """Verify S3 bucket accessibility for health/readiness probes."""
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except Exception as exc:
            raise _map_s3_error(exc, context=f"head_bucket:{self._bucket}") from exc

    def create_project_workspace(self, project_slug: str) -> WorkspaceInfo:
        prefix = self._project_prefix(project_slug)
        marker_key = f"{prefix}.workspace.json"
        payload = json.dumps(
            {
                "project_slug": project_slug,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "directories": list(PROJECT_WORKSPACE_DIRS),
            }
        ).encode("utf-8")
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=marker_key,
                Body=payload,
                ContentType="application/json",
            )
        except Exception as exc:
            raise _map_s3_error(exc, context=f"create_workspace:{project_slug}") from exc
        return WorkspaceInfo(
            project_slug=project_slug,
            workspace_path=f"s3://{self._bucket}/{prefix}",
            directories=list(PROJECT_WORKSPACE_DIRS),
        )

    def create_directory(self, project_slug: str, relative_path: str) -> str:
        rel = _normalize_relative_path(relative_path)
        prefix = self._project_prefix(project_slug)
        key = f"{prefix}{rel}/" if rel else prefix
        try:
            self._client.put_object(Bucket=self._bucket, Key=key, Body=b"")
        except Exception as exc:
            raise _map_s3_error(exc, context=f"create_directory:{key}") from exc
        return f"s3://{self._bucket}/{key}"

    def save_file(
        self,
        project_slug: str,
        relative_path: str,
        content: bytes | str,
        *,
        overwrite: bool = False,
    ) -> FileMetadata:
        key = self._object_key(project_slug, relative_path)
        rel = _normalize_relative_path(relative_path)
        data = content.encode("utf-8") if isinstance(content, str) else content

        digest = hashlib.sha256(data).hexdigest()
        now = datetime.now(timezone.utc)
        try:
            if not overwrite:
                if len(data) > 5 * 1024 * 1024 * 1024:
                    raise StorageError(
                        "Atomic create-if-absent (overwrite=False) is not supported for objects "
                        "larger than 5 GiB."
                    )
                self._client.put_object(
                    Bucket=self._bucket,
                    Key=key,
                    Body=data,
                    Metadata={"adb-sha256": digest},
                    IfNoneMatch="*",
                )
            elif len(data) > 5 * 1024 * 1024 and hasattr(self._client, "upload_fileobj"):
                self._client.upload_fileobj(
                    io.BytesIO(data),
                    self._bucket,
                    key,
                    ExtraArgs={"Metadata": {"adb-sha256": digest}},
                )
            else:
                self._client.put_object(
                    Bucket=self._bucket,
                    Key=key,
                    Body=data,
                    Metadata={"adb-sha256": digest},
                )
        except Exception as exc:
            raise _map_s3_error(exc, context=f"save_file:{key}") from exc

        return FileMetadata(
            relative_path=rel,
            size_bytes=len(data),
            sha256=digest,
            modified_at=now,
        )

    def _read_stream(self, body: Any) -> bytes:
        if hasattr(body, "iter_chunks"):
            chunks = [chunk for chunk in body.iter_chunks(chunk_size=_CHUNK_SIZE) if chunk]
            return b"".join(chunks)
        raw = body.read()
        return bytes(raw)

    def read_file(self, project_slug: str, relative_path: str) -> bytes:
        key = self._object_key(project_slug, relative_path)
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=key)
            return self._read_stream(resp["Body"])
        except Exception as exc:
            raise _map_s3_error(exc, context=f"read_file:{key}") from exc

    def delete_file(self, project_slug: str, relative_path: str) -> None:
        key = self._object_key(project_slug, relative_path)
        if not self.file_exists(project_slug, relative_path):
            raise FileNotFoundStorageError(
                f"Object {relative_path!r} does not exist in project {project_slug!r}"
            )
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            raise _map_s3_error(exc, context=f"delete_file:{key}") from exc

    def _list_raw_keys(self, prefix: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
            if token is not None:
                kwargs["ContinuationToken"] = token
            try:
                resp = self._client.list_objects_v2(**kwargs)
            except Exception as exc:
                raise _map_s3_error(exc, context=f"list:{prefix}") from exc
            contents = resp.get("Contents", []) or []
            items.extend(contents)
            if not resp.get("IsTruncated"):
                break
            token = resp.get("NextContinuationToken")
            if not token:
                break
        return items

    def list_files(self, project_slug: str, relative_path: str = "") -> list[FileMetadata]:
        proj_prefix = self._project_prefix(project_slug)
        rel = _normalize_relative_path(relative_path)
        search_prefix = f"{proj_prefix}{rel}/" if rel else proj_prefix
        objects = self._list_raw_keys(search_prefix)

        results: list[FileMetadata] = []
        for obj in objects:
            key = str(obj.get("Key", ""))
            if not key.startswith(proj_prefix) or key.endswith("/"):
                continue
            rel_key = key[len(proj_prefix) :]
            if rel_key == ".workspace.json":
                continue
            size = int(obj.get("Size", 0))
            modified = obj.get("LastModified")
            if not isinstance(modified, datetime):
                modified = datetime.now(timezone.utc)
            elif modified.tzinfo is None:
                modified = modified.replace(tzinfo=timezone.utc)
            sha = self.calculate_checksum(project_slug, rel_key)
            results.append(
                FileMetadata(
                    relative_path=rel_key,
                    size_bytes=size,
                    sha256=sha,
                    modified_at=modified,
                )
            )
        results.sort(key=lambda m: m.relative_path)
        return results

    def file_exists(self, project_slug: str, relative_path: str) -> bool:
        key = self._object_key(project_slug, relative_path)
        try:
            self._client.head_object(Bucket=self._bucket, Key=key)
            return True
        except Exception as exc:
            code, status = _error_code_and_status(exc)
            if code in {"NoSuchKey", "404", "NotFound"} or status == 404:
                return False
            raise _map_s3_error(exc, context=f"file_exists:{key}") from exc

    def calculate_checksum(self, project_slug: str, relative_path: str) -> str:
        key = self._object_key(project_slug, relative_path)
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=key)
            body = resp["Body"]
            hasher = hashlib.sha256()
            if hasattr(body, "iter_chunks"):
                for chunk in body.iter_chunks(chunk_size=_CHUNK_SIZE):
                    if chunk:
                        hasher.update(chunk)
            else:
                hasher.update(body.read())
            return hasher.hexdigest()
        except Exception as exc:
            raise _map_s3_error(exc, context=f"checksum:{key}") from exc

    def get_project_storage_usage(self, project_slug: str) -> StorageUsage:
        proj_prefix = self._project_prefix(project_slug)
        objects = self._list_raw_keys(proj_prefix)
        exists = len(objects) > 0
        total_bytes = 0
        file_count = 0
        dirs: set[str] = set()
        for obj in objects:
            key = str(obj.get("Key", ""))
            if not key.startswith(proj_prefix):
                continue
            rel = key[len(proj_prefix) :]
            if rel.endswith("/") or rel == ".workspace.json":
                continue
            total_bytes += int(obj.get("Size", 0))
            file_count += 1
            if "/" in rel:
                dirs.add(rel.rsplit("/", 1)[0])
        return StorageUsage(
            project_slug=project_slug,
            workspace_path=f"s3://{self._bucket}/{proj_prefix}",
            exists=exists,
            total_bytes=total_bytes,
            file_count=file_count,
            directory_count=len(dirs),
        )

    def _sha256_of_key(self, key: str) -> str:
        """Compute SHA-256 hex digest of an S3 object by streaming chunks."""
        try:
            resp = self._client.get_object(Bucket=self._bucket, Key=key)
            body = resp["Body"]
            hasher = hashlib.sha256()
            if hasattr(body, "iter_chunks"):
                for chunk in body.iter_chunks(chunk_size=_CHUNK_SIZE):
                    if chunk:
                        hasher.update(chunk)
            else:
                hasher.update(body.read())
            return hasher.hexdigest()
        except Exception as exc:
            raise _map_s3_error(exc, context=f"checksum:{key}") from exc

    def _is_archive_prefix(self, prefix: str) -> bool:
        """Verify that `prefix` is strictly scoped under the `_archived/` namespace."""
        base = f"{self._prefix}/_archived/" if self._prefix else "_archived/"
        return prefix.startswith(base) and len(prefix) > len(base)

    def _copy_and_verify_prefix(
        self, src_prefix: str, dst_prefix: str
    ) -> list[tuple[str, str, str]]:
        """Copy objects from `src_prefix` to `dst_prefix` and verify SHA-256 of each copy.

        If any copy or verification fails, deletes only the destination keys created by
        this attempt and leaves `src_prefix` untouched.
        """
        objects = self._list_raw_keys(src_prefix)
        copied: list[tuple[str, str, str]] = []
        created_dst_keys: list[str] = []
        try:
            for obj in objects:
                src_key = str(obj.get("Key", ""))
                if not src_key.startswith(src_prefix):
                    continue
                src_sha = self._sha256_of_key(src_key)
                suffix = src_key[len(src_prefix) :]
                dst_key = f"{dst_prefix}{suffix}"
                self._client.copy_object(
                    Bucket=self._bucket,
                    CopySource={"Bucket": self._bucket, "Key": src_key},
                    Key=dst_key,
                )
                created_dst_keys.append(dst_key)
                dst_sha = self._sha256_of_key(dst_key)
                if dst_sha != src_sha:
                    raise StorageError(
                        f"Checksum mismatch copying {src_key!r} -> {dst_key!r}: "
                        f"expected {src_sha}, got {dst_sha}"
                    )
                copied.append((src_key, dst_key, src_sha))
        except Exception as exc:
            for dst_key in created_dst_keys:
                with contextlib.suppress(Exception):
                    self._client.delete_object(Bucket=self._bucket, Key=dst_key)
            raise _map_s3_error(exc, context=f"copy_prefix:{src_prefix}->{dst_prefix}") from exc
        return copied

    def _delete_keys(self, keys: list[str]) -> None:
        for key in keys:
            try:
                self._client.delete_object(Bucket=self._bucket, Key=key)
            except Exception as exc:
                raise _map_s3_error(exc, context=f"delete_key:{key}") from exc

    def _compensate_partial_staging(
        self,
        *,
        copied: list[tuple[str, str, str]],
        deleted_src_keys: list[str],
    ) -> None:
        """Restore deleted original keys from archive and verify checksums before cleanup."""
        deleted_set = set(deleted_src_keys)
        for src_key, dst_key, expected_sha in copied:
            if src_key not in deleted_set:
                continue
            self._client.copy_object(
                Bucket=self._bucket,
                CopySource={"Bucket": self._bucket, "Key": dst_key},
                Key=src_key,
            )
            restored_sha = self._sha256_of_key(src_key)
            if restored_sha != expected_sha:
                raise StorageError(
                    f"Restored object {src_key!r} failed checksum verification: "
                    f"expected {expected_sha}, got {restored_sha}"
                )

    def stage_project_workspace(self, project_slug: str) -> str | None:
        """Archive project prefix objects into `_archived/` with self-compensating rollback."""
        proj_prefix = self._project_prefix(project_slug)
        objects = self._list_raw_keys(proj_prefix)
        if not objects:
            return None
        archive_prefix = self._archive_prefix(project_slug)
        copied = self._copy_and_verify_prefix(proj_prefix, archive_prefix)

        deleted_src_keys: list[str] = []
        try:
            for src_key, _, _ in copied:
                self._client.delete_object(Bucket=self._bucket, Key=src_key)
                deleted_src_keys.append(src_key)
        except Exception as del_exc:
            try:
                self._compensate_partial_staging(
                    copied=copied,
                    deleted_src_keys=deleted_src_keys,
                )
            except Exception as restore_exc:
                # Preserve archive_prefix so no data is lost!
                raise StorageError(
                    f"Failed deleting original object for {project_slug!r} ({del_exc}) "
                    f"and restoration failed ({restore_exc}); archived objects are preserved "
                    f"at {archive_prefix!r}."
                ) from del_exc

            # Only delete archive objects after restoration has been verified.
            for _, dst_key, _ in copied:
                with contextlib.suppress(Exception):
                    self._client.delete_object(Bucket=self._bucket, Key=dst_key)
            raise StorageError(
                f"Failed deleting original object for {project_slug!r} ({del_exc}); "
                "workspace was safely restored from archive."
            ) from del_exc

        return archive_prefix

    def restore_staged_workspace(self, project_slug: str, staged_path: str) -> None:
        """Restore staged/archived prefix objects back to the project prefix on DB rollback."""
        if not self._is_archive_prefix(staged_path):
            raise StorageError(f"Refusing to restore non-archive prefix {staged_path!r}.")
        proj_prefix = self._project_prefix(project_slug)
        restored = self._copy_and_verify_prefix(staged_path, proj_prefix)
        self._delete_keys([src_key for src_key, _, _ in restored])

    def finalize_staged_deletion(self, staged_path: str) -> None:
        """Permanently delete archived objects after DB commit succeeds."""
        if not self._is_archive_prefix(staged_path):
            raise StorageError(f"Refusing to delete non-archive prefix {staged_path!r}.")
        objects = self._list_raw_keys(staged_path)
        keys = [str(obj.get("Key", "")) for obj in objects if obj.get("Key")]
        self._delete_keys(keys)

    def delete_project_workspace(
        self,
        project_slug: str,
        *,
        confirm: bool = False,
        archive: bool = False,
    ) -> str | None:
        if not confirm and not archive:
            raise WorkspaceDeletionNotConfirmedError(
                f"Deletion of workspace {project_slug!r} requires confirm=True or archive=True"
            )
        staged = self.stage_project_workspace(project_slug)
        if staged is None:
            return None
        if archive:
            return staged
        self.finalize_staged_deletion(staged)
        return None
