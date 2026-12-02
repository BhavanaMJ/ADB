"""SQLAlchemy ORM models for Phase 6 human review, rights, release governance, and audit."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import (
    Base,
    TimestampMixin,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    utc_now,
)


class ReviewCase(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Human review case bound to one exact immutable dataset export version."""

    __tablename__ = "review_cases"
    __table_args__ = (
        Index("ix_review_cases_project_status", "project_id", "review_status"),
        Index(
            "ix_review_cases_export_identity",
            "project_id",
            "workflow_run_id",
            "export_version",
            "export_digest",
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    export_version: Mapped[int] = mapped_column(Integer, nullable=False)
    export_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    dataset_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    review_package_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)

    intended_use: Mapped[str] = mapped_column(String(32), nullable=False)
    review_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    quality_review_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    rights_review_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    overall_approval_status: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    assigned_reviewer: Mapped[str | None] = mapped_column(String(128), nullable=True)
    review_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    evidence_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    decisions: Mapped[list["ReviewDecision"]] = relationship(
        "ReviewDecision",
        back_populates="review_case",
        cascade="all, delete-orphan",
        order_by="ReviewDecision.created_at",
    )
    rights_reviews: Mapped[list["RightsReview"]] = relationship(
        "RightsReview",
        back_populates="review_case",
        cascade="all, delete-orphan",
    )
    release_records: Mapped[list["ReleaseRecord"]] = relationship(
        "ReleaseRecord",
        back_populates="review_case",
        cascade="all, delete-orphan",
    )


class ReviewDecision(UUIDPrimaryKeyMixin, Base):
    """Append-only human review decision bound to an export version and digest."""

    __tablename__ = "review_decisions"
    __table_args__ = (
        Index("ix_review_decisions_case_cat", "review_case_id", "decision_category"),
    )

    review_case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("review_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    decision_category: Mapped[str] = mapped_column(String(32), nullable=False)
    decision: Mapped[str] = mapped_column(String(64), nullable=False)
    operator_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_references: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    export_version: Mapped[int] = mapped_column(Integer, nullable=False)
    export_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, nullable=False)

    review_case: Mapped[ReviewCase] = relationship("ReviewCase", back_populates="decisions")


class RightsReview(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Per-source rights assessment for an acquired source item represented in an export."""

    __tablename__ = "rights_reviews"
    __table_args__ = (
        UniqueConstraint(
            "review_case_id",
            "acquired_source_item_id",
            name="uq_rights_review_case_item",
        ),
        Index("ix_rights_reviews_case", "review_case_id"),
    )

    review_case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("review_cases.id", ondelete="CASCADE"),
        nullable=False,
    )
    acquired_source_item_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("acquired_source_items.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_item_id: Mapped[str] = mapped_column(String(256), nullable=False)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    recorded_creator: Mapped[str | None] = mapped_column(String(256), nullable=True)
    reported_license: Mapped[str | None] = mapped_column(String(256), nullable=True)
    license_evidence_status: Mapped[str] = mapped_column(String(32), nullable=False)
    commercial_use_decision: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    redistribution_decision: Mapped[str] = mapped_column(
        String(32), default="pending", nullable=False
    )
    attribution_requirements: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_references: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    operator_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    review_case: Mapped[ReviewCase] = relationship("ReviewCase", back_populates="rights_reviews")


class ReleaseRecord(UUIDPrimaryKeyMixin, Base):
    """Immutable release-governance approval record for an exact export version and intent."""

    __tablename__ = "release_records"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "workflow_run_id",
            "export_version",
            "export_digest",
            "intended_use",
            name="uq_release_record_export_intent",
        ),
        Index("ix_release_records_project_wf", "project_id", "workflow_run_id"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    review_case_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("review_cases.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    export_version: Mapped[int] = mapped_column(Integer, nullable=False)
    export_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    intended_use: Mapped[str] = mapped_column(String(32), nullable=False)
    release_decision: Mapped[str] = mapped_column(String(32), default="approved", nullable=False)
    quality_gate_result: Mapped[str] = mapped_column(String(32), nullable=False)
    rights_gate_result: Mapped[str] = mapped_column(String(32), nullable=False)
    provenance_gate_result: Mapped[str] = mapped_column(String(32), nullable=False)
    gate_results: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    approval_evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    operator_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot_path: Mapped[str] = mapped_column(String(512), nullable=False)
    snapshot_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    withdrawn_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    withdrawn_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    withdrawn_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    withdrawal_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, nullable=False)

    review_case: Mapped[ReviewCase] = relationship(
        "ReviewCase", back_populates="release_records"
    )


class AuditEvent(UUIDPrimaryKeyMixin, Base):
    """Append-only governance audit event record."""

    __tablename__ = "governance_audit_events"
    __table_args__ = (
        Index("ix_audit_events_review_created", "review_case_id", "created_at"),
        Index("ix_audit_events_release_created", "release_record_id", "created_at"),
    )

    review_case_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("review_cases.id", ondelete="CASCADE"),
        nullable=True,
    )
    release_record_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_records.id", ondelete="CASCADE"),
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    previous_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    new_status: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_references: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, nullable=False)

