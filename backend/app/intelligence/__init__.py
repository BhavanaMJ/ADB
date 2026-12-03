"""Phase 8 Dataset Intelligence & Generation Optimization subsystem (text + tabular)."""

from app.intelligence.coverage_analyzer import CoverageAnalyzer
from app.intelligence.exceptions import (
    IntelligenceError,
    IntelligenceExecutionError,
    IntelligenceNotFoundError,
    UnsupportedModalityError,
)
from app.intelligence.models import (
    AnalyzeIntelligenceRequest,
    CategoryCoverageItem,
    CoverageAnalysis,
    DatasetIntelligenceReport,
    IntelligenceFinding,
    NumericColumnStats,
    RegenerationAttemptRecord,
    RegenerationOutcome,
    SpecDiagnosticReport,
    SpecDiagnosticsRequest,
    TabularIntelligenceSummary,
    TargetedRegenerationRequest,
    TextIntelligenceSummary,
)
from app.intelligence.regeneration import (
    TargetedRegenerator,
    build_inline_schema_definition,
    resolve_category_field,
)
from app.intelligence.service import DatasetIntelligenceService
from app.intelligence.spec_analyzer import (
    SpecIntelligenceAnalyzer,
    extract_expected_categories,
    resolve_modality,
)
from app.intelligence.tabular_analyzer import TabularIntelligenceAnalyzer
from app.intelligence.text_analyzer import TextIntelligenceAnalyzer

__all__ = [
    "AnalyzeIntelligenceRequest",
    "CategoryCoverageItem",
    "CoverageAnalysis",
    "CoverageAnalyzer",
    "DatasetIntelligenceReport",
    "DatasetIntelligenceService",
    "IntelligenceError",
    "IntelligenceExecutionError",
    "IntelligenceFinding",
    "IntelligenceNotFoundError",
    "NumericColumnStats",
    "RegenerationAttemptRecord",
    "RegenerationOutcome",
    "SpecDiagnosticReport",
    "SpecDiagnosticsRequest",
    "SpecIntelligenceAnalyzer",
    "TabularIntelligenceAnalyzer",
    "TabularIntelligenceSummary",
    "TargetedRegenerationRequest",
    "TargetedRegenerator",
    "TextIntelligenceAnalyzer",
    "TextIntelligenceSummary",
    "UnsupportedModalityError",
    "build_inline_schema_definition",
    "extract_expected_categories",
    "resolve_category_field",
    "resolve_modality",
]

