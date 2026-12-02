"""Secure local tabular dataset importer (CSV, JSON, JSONL, optional Parquet)."""

import csv
import hashlib
import importlib
import io
import json
import uuid
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from app.acquisition.exceptions import LocalImportError

_ALLOWED_EXTENSIONS = frozenset({".csv", ".json", ".jsonl", ".parquet"})
_BLOCKED_ARCHIVE_PREFIXES = (b"PK\x03\x04", b"\x1f\x8b\x08", b"BZh", b"\xfd7zXZ", b"Rar!")
_MAX_WARNING_SAMPLES = 25


def _skip_ws(text: str, idx: int) -> int:
    """Advance index past JSON whitespace characters."""
    length = len(text)
    while idx < length and text[idx] in " \t\r\n":
        idx += 1
    return idx


def _sanitize_filename(raw_name: str) -> str:
    """Validate uploaded filename against path traversal and unsupported extensions."""
    if not raw_name or "\x00" in raw_name or "\\" in raw_name or "/" in raw_name:
        raise LocalImportError(f"Unsafe or invalid import filename: {raw_name!r}")
    name = PurePosixPath(raw_name.strip()).name
    if not name or name in {".", ".."} or name.startswith("."):
        raise LocalImportError(f"Invalid import filename: {raw_name!r}")
    ext = PurePosixPath(name).suffix.lower()
    if ext not in _ALLOWED_EXTENSIONS:
        raise LocalImportError(
            f"Unsupported import extension {ext!r}. Allowed: {sorted(_ALLOWED_EXTENSIONS)}."
        )
    return name


@dataclass(frozen=True)
class ParsedImportDataset:
    """Validated and parsed local dataset payload with provenance metadata."""

    filename: str
    file_format: str
    sha256: str
    file_size_bytes: int
    records: list[dict[str, Any]]
    columns: list[str]
    malformed_row_count: int
    warnings: list[str]


class LocalDatasetImporter:
    """Validates and parses user-imported CSV, JSON, JSONL, and Parquet datasets."""

    def __init__(
        self,
        *,
        max_bytes: int = 25 * 1024 * 1024,
        max_rows: int = 50000,
    ) -> None:
        self._max_bytes = max_bytes
        self._max_rows = max_rows

    def parse_bytes(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        parquet_module: Any | None = None,
    ) -> ParsedImportDataset:
        """Validate extension, magic bytes, encoding, size, and parse records."""
        clean_name = _sanitize_filename(filename)
        ext = PurePosixPath(clean_name).suffix.lower()

        if not raw_bytes:
            raise LocalImportError("Imported file is empty.")
        if len(raw_bytes) > self._max_bytes:
            raise LocalImportError(
                f"Imported file size ({len(raw_bytes)} bytes) exceeds max limit "
                f"({self._max_bytes} bytes)."
            )

        # Reject archives and executables regardless of filename extension.
        if ext != ".parquet" and raw_bytes.startswith(_BLOCKED_ARCHIVE_PREFIXES):
            raise LocalImportError("Archive or compressed payloads are not allowed for import.")
        if raw_bytes.startswith((b"\x7fELF", b"MZ")):
            raise LocalImportError("Executable binary payloads are not allowed for import.")

        digest = hashlib.sha256(raw_bytes).hexdigest()
        warnings: list[str] = []
        malformed_rows = 0

        if ext == ".csv":
            records, columns, malformed_rows, warnings = self._parse_csv(raw_bytes)
            fmt = "csv"
        elif ext == ".json":
            records, columns, malformed_rows, warnings = self._parse_json(raw_bytes)
            fmt = "json"
        elif ext == ".jsonl":
            records, columns, malformed_rows, warnings = self._parse_jsonl(raw_bytes)
            fmt = "jsonl"
        else:
            records, columns, malformed_rows, warnings = self._parse_parquet(
                raw_bytes, parquet_module=parquet_module
            )
            fmt = "parquet"

        if len(records) > self._max_rows:
            raise LocalImportError(
                f"Imported dataset row count ({len(records)}) exceeds max limit ({self._max_rows})."
            )
        if not records:
            raise LocalImportError(
                f"No valid records found in {clean_name!r} (malformed_rows={malformed_rows})."
            )

        return ParsedImportDataset(
            filename=clean_name,
            file_format=fmt,
            sha256=digest,
            file_size_bytes=len(raw_bytes),
            records=records,
            columns=columns,
            malformed_row_count=malformed_rows,
            warnings=warnings,
        )

    def _decode_utf8(self, raw_bytes: bytes) -> str:
        try:
            return raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise LocalImportError(f"File must be valid UTF-8 text: {exc}") from exc

    def _parse_csv(
        self, raw_bytes: bytes
    ) -> tuple[list[dict[str, Any]], list[str], int, list[str]]:
        text = self._decode_utf8(raw_bytes)
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise LocalImportError("CSV file is missing a header row.")
        columns = [str(c) for c in reader.fieldnames if c is not None]
        records: list[dict[str, Any]] = []
        malformed = 0
        warnings: list[str] = []
        for row_num, row in enumerate(reader, start=2):
            if None in row or any(k is None for k in row):
                malformed += 1
                if len(warnings) < _MAX_WARNING_SAMPLES:
                    warnings.append(f"CSV row {row_num} has mismatched column count.")
                continue
            if len(row) != len(columns):
                malformed += 1
                if len(warnings) < _MAX_WARNING_SAMPLES:
                    warnings.append(f"CSV row {row_num} is incomplete.")
                continue
            if len(records) >= self._max_rows:
                raise LocalImportError(f"CSV exceeds maximum row limit ({self._max_rows}).")
            cleaned = {str(k): v for k, v in row.items()}
            cleaned.setdefault("record_id", f"import-{uuid.uuid4().hex[:8]}-{len(records) + 1}")
            cleaned["origin"] = "sourced"
            records.append(cleaned)
        if malformed > _MAX_WARNING_SAMPLES:
            warnings.append(
                "Additional malformed CSV rows omitted from sample list "
                f"(total malformed={malformed})."
            )
        return records, columns, malformed, warnings

    def _parse_json(
        self, raw_bytes: bytes
    ) -> tuple[list[dict[str, Any]], list[str], int, list[str]]:
        text = self._decode_utf8(raw_bytes)
        decoder = json.JSONDecoder()
        idx = _skip_ws(text, 0)
        if idx >= len(text):
            raise LocalImportError("Malformed JSON file: empty content.")
        if text[idx] != "[":
            try:
                decoder.raw_decode(text, idx)
            except json.JSONDecodeError as exc:
                raise LocalImportError(f"Malformed JSON file: {exc}") from exc
            raise LocalImportError("JSON dataset import must contain a top-level JSON array.")

        idx = _skip_ws(text, idx + 1)
        if idx >= len(text):
            raise LocalImportError("Malformed JSON file: unterminated JSON array.")
        if text[idx] == "]":
            if _skip_ws(text, idx + 1) != len(text):
                raise LocalImportError(
                    "Malformed JSON file: trailing characters after JSON array."
                )
            return [], [], 0, []

        records: list[dict[str, Any]] = []
        cols: set[str] = set()
        malformed = 0
        warnings: list[str] = []
        elem_idx = 0

        while True:
            elem_idx += 1
            try:
                item, next_idx = decoder.raw_decode(text, idx)
            except json.JSONDecodeError as exc:
                raise LocalImportError(f"Malformed JSON file: {exc}") from exc

            if not isinstance(item, dict):
                malformed += 1
                if len(warnings) < _MAX_WARNING_SAMPLES:
                    warnings.append(f"JSON element {elem_idx} is not an object.")
            else:
                if len(records) >= self._max_rows:
                    raise LocalImportError(
                        f"JSON exceeds maximum row limit ({self._max_rows})."
                    )
                rec = dict(item)
                cols.update(str(k) for k in rec)
                rec.setdefault(
                    "record_id", f"import-{uuid.uuid4().hex[:8]}-{len(records) + 1}"
                )
                rec["origin"] = "sourced"
                records.append(rec)

            idx = _skip_ws(text, next_idx)
            if idx >= len(text):
                raise LocalImportError("Malformed JSON file: unterminated JSON array.")
            if text[idx] == ",":
                idx = _skip_ws(text, idx + 1)
                if idx >= len(text) or text[idx] == "]":
                    raise LocalImportError(
                        "Malformed JSON file: trailing comma in JSON array."
                    )
                continue
            if text[idx] == "]":
                if _skip_ws(text, idx + 1) != len(text):
                    raise LocalImportError(
                        "Malformed JSON file: trailing characters after JSON array."
                    )
                break
            raise LocalImportError("Malformed JSON file: expected ',' or ']' in JSON array.")

        if malformed > _MAX_WARNING_SAMPLES:
            warnings.append(
                f"Additional malformed JSON elements omitted (total malformed={malformed})."
            )
        return records, sorted(cols), malformed, warnings

    def _parse_jsonl(
        self, raw_bytes: bytes
    ) -> tuple[list[dict[str, Any]], list[str], int, list[str]]:
        text = self._decode_utf8(raw_bytes)
        records: list[dict[str, Any]] = []
        cols: set[str] = set()
        malformed = 0
        warnings: list[str] = []
        for line_no, raw_line in enumerate(io.StringIO(text), start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                malformed += 1
                if len(warnings) < _MAX_WARNING_SAMPLES:
                    warnings.append(f"JSONL line {line_no} is malformed JSON.")
                continue
            if not isinstance(obj, dict):
                malformed += 1
                if len(warnings) < _MAX_WARNING_SAMPLES:
                    warnings.append(f"JSONL line {line_no} is not a JSON object.")
                continue
            if len(records) >= self._max_rows:
                raise LocalImportError(
                    f"JSONL exceeds maximum row limit ({self._max_rows})."
                )
            rec = dict(obj)
            cols.update(str(k) for k in rec)
            rec.setdefault("record_id", f"import-{uuid.uuid4().hex[:8]}-{len(records) + 1}")
            rec["origin"] = "sourced"
            records.append(rec)
        if malformed > _MAX_WARNING_SAMPLES:
            warnings.append(
                f"Additional malformed JSONL lines omitted (total malformed={malformed})."
            )
        return records, sorted(cols), malformed, warnings

    def _parse_parquet(
        self, raw_bytes: bytes, *, parquet_module: Any | None = None
    ) -> tuple[list[dict[str, Any]], list[str], int, list[str]]:
        if not raw_bytes.startswith(b"PAR1"):
            raise LocalImportError("Invalid Parquet file header (missing PAR1 magic bytes).")
        pq = parquet_module
        if pq is None:
            try:
                pq = importlib.import_module("pyarrow.parquet")
            except ImportError as exc:
                raise LocalImportError(
                    "Parquet import requires optional 'pyarrow' package."
                ) from exc
        try:
            table = pq.read_table(io.BytesIO(raw_bytes))
            columns = [str(name) for name in table.column_names]
            raw_rows = table.to_pylist()
        except Exception as exc:
            raise LocalImportError(f"Malformed Parquet file: {exc}") from exc

        records: list[dict[str, Any]] = []
        for row in raw_rows:
            rec = dict(row)
            rec.setdefault("record_id", f"import-{uuid.uuid4().hex[:8]}-{len(records) + 1}")
            rec["origin"] = "sourced"
            records.append(rec)
        return records, columns, 0, []

