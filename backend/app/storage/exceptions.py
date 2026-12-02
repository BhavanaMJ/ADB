"""Typed exceptions for filesystem storage operations."""


class StorageError(Exception):
    """Base exception for storage subsystem errors."""


class PathTraversalError(StorageError):
    """Raised when a path attempts to escape the allowed project workspace."""


class InvalidSlugError(StorageError):
    """Raised when a project slug is empty, malformed, or unsafe."""


class FileAlreadyExistsError(StorageError):
    """Raised when attempting to write an existing file with overwrite=False."""


class FileNotFoundStorageError(StorageError):
    """Raised when a requested file or workspace does not exist."""


class StoragePermissionError(StorageError):
    """Raised when a filesystem operation fails due to OS permissions."""


class WorkspaceDeletionNotConfirmedError(StorageError):
    """Raised when destructive workspace deletion is attempted without confirmation."""
