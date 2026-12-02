"""Dataset validation and deduplication engine package."""

from app.validators.duplicate_detector import DuplicateDetector
from app.validators.exceptions import DeduplicationError, ValidationEngineError
from app.validators.models import (
    DeduplicationAuditEntry,
    DeduplicationConfig,
    DeduplicationMetrics,
    DeduplicationReport,
    DuplicateGroup,
    ExtraFieldPolicy,
    FindingSeverity,
    ValidationFinding,
    ValidationReport,
    ValidationStatus,
)
from app.validators.quality_validator import QualityValidator
from app.validators.schema_validator import SchemaValidator
from app.validators.validation_pipeline import ValidationPipeline

__all__ = [
    "DeduplicationAuditEntry",
    "DeduplicationConfig",
    "DeduplicationError",
    "DeduplicationMetrics",
    "DeduplicationReport",
    "DuplicateDetector",
    "DuplicateGroup",
    "ExtraFieldPolicy",
    "FindingSeverity",
    "QualityValidator",
    "SchemaValidator",
    "ValidationEngineError",
    "ValidationFinding",
    "ValidationPipeline",
    "ValidationReport",
    "ValidationStatus",
]
