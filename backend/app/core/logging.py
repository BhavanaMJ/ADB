"""Structured logging setup and request correlation context for the ADB backend."""

import contextvars
import json
import logging
import re
import sys
import uuid
from datetime import datetime, timezone
from typing import Any

_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)


def sanitize_request_id(raw_request_id: str | None) -> str:
    """Validate an incoming request ID to prevent log injection, or generate a fresh one."""
    if raw_request_id is not None:
        cleaned = raw_request_id.strip()
        if _REQUEST_ID_PATTERN.fullmatch(cleaned):
            return cleaned
    return uuid.uuid4().hex


class JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON objects with correlation context."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        req_id = getattr(record, "request_id", None) or request_id_var.get()
        if req_id:
            payload["request_id"] = req_id
        telemetry = getattr(record, "telemetry", None)
        if isinstance(telemetry, dict):
            payload.update(telemetry)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO", log_format: str = "json") -> None:
    """Configure root logger with either JSON or human-readable text output."""
    root_logger = logging.getLogger()
    root_logger.setLevel(level.upper())

    handler = logging.StreamHandler(sys.stdout)
    if log_format.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s | %(message)s")
        )

    root_logger.handlers.clear()
    root_logger.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    """Return a named logger."""
    return logging.getLogger(name)

