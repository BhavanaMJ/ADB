"""Central registry for source discovery providers."""

from app.acquisition.exceptions import ProviderError
from app.acquisition.models import ProviderDescriptor
from app.acquisition.providers.base import SourceProvider
from app.acquisition.providers.openverse import OpenverseProvider
from app.acquisition.providers.wikimedia import WikimediaCommonsProvider
from app.core.config import Settings, get_settings


class ProviderRegistry:
    """Thread-safe registry mapping provider_id to SourceProvider instances."""

    def __init__(self) -> None:
        self._providers: dict[str, SourceProvider] = {}

    def register(self, provider: SourceProvider) -> None:
        self._providers[provider.provider_id] = provider

    def get(self, provider_id: str) -> SourceProvider:
        key = provider_id.strip().lower()
        if key not in self._providers:
            raise ProviderError(
                f"Unknown source provider {provider_id!r}. "
                f"Registered providers: {sorted(self._providers)}."
            )
        return self._providers[key]

    def list_descriptors(self) -> list[ProviderDescriptor]:
        return [self._providers[k].descriptor() for k in sorted(self._providers)]


def build_provider_registry(settings: Settings | None = None) -> ProviderRegistry:
    """Build default provider registry with Openverse and Wikimedia Commons."""
    cfg = settings or get_settings()
    registry = ProviderRegistry()
    registry.register(
        OpenverseProvider(
            api_key=cfg.openverse_api_key,
            user_agent=cfg.wikimedia_user_agent,
            timeout_seconds=cfg.acquisition_read_timeout,
        )
    )
    registry.register(
        WikimediaCommonsProvider(
            user_agent=cfg.wikimedia_user_agent,
            timeout_seconds=cfg.acquisition_read_timeout,
        )
    )
    return registry

