"""ModelConfiguration ORM model for configurable LLM providers and models."""

from enum import Enum
from typing import Any

from sqlalchemy import JSON, Boolean, Index, String, UniqueConstraint
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LLMProviderType(str, Enum):
    """Supported LLM provider identifiers."""

    OPENROUTER = "OPENROUTER"
    OLLAMA = "OLLAMA"


class ModelConfiguration(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Configurable model entry (never stores API secrets)."""

    __tablename__ = "model_configurations"
    __table_args__ = (
        UniqueConstraint("provider", "model_name", name="uq_model_config_provider_name"),
        Index("ix_model_configurations_provider", "provider"),
        Index("ix_model_configurations_enabled", "enabled"),
    )

    provider: Mapped[LLMProviderType] = mapped_column(
        SAEnum(LLMProviderType, name="llm_provider_type", native_enum=False),
        nullable=False,
    )
    model_name: Mapped[str] = mapped_column(String(255), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    default_for_tasks: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    configuration: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
