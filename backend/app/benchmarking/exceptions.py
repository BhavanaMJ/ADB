"""Explicit exceptions for dataset profiling and benchmarking."""


class BenchmarkEngineError(Exception):
    """Raised when benchmarking encounters an invalid configuration or input."""


class SplitGenerationError(BenchmarkEngineError):
    """Raised when dataset split configuration is invalid."""

