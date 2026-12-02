"""Source discovery providers package."""

from app.acquisition.providers.base import SourceProvider
from app.acquisition.providers.openverse import OpenverseProvider
from app.acquisition.providers.registry import ProviderRegistry, build_provider_registry
from app.acquisition.providers.wikimedia import WikimediaCommonsProvider

__all__ = [
    "OpenverseProvider",
    "ProviderRegistry",
    "SourceProvider",
    "WikimediaCommonsProvider",
    "build_provider_registry",
]

