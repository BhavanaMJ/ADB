"""Exceptions for prompt, schema, and dataset template registries."""


class RegistryError(Exception):
    """Base exception for registry loading and validation errors."""


class PromptNotFoundError(RegistryError):
    """Raised when a requested prompt or prompt version does not exist."""


class PromptVariableError(RegistryError):
    """Raised when required prompt template variables are missing."""


class SchemaNotFoundError(RegistryError):
    """Raised when a requested schema or schema version does not exist."""


class SchemaValidationError(RegistryError):
    """Raised when a schema file or record fails Pydantic validation."""


class TemplateNotFoundError(RegistryError):
    """Raised when a requested dataset template does not exist."""


class TemplateCompatibilityError(RegistryError):
    """Raised when a template is incompatible with a dataset specification."""
