"""Repository layer for Phase 6 review cases, decisions, rights reviews, releases, and audit."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.review import (
    AuditEvent,
    ReleaseRecord,
    ReviewCase,
    ReviewDecision,
    RightsReview,
)


class ReviewRepository:
    """Data-access methods for review and release governance entities."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def add_review_case(self, case: ReviewCase) -> ReviewCase:
        self._db.add(case)
        self._db.flush()
        return case

    def get_review_case(self, review_id: uuid.UUID) -> ReviewCase | None:
        return self._db.get(ReviewCase, review_id)

    def find_active_review_case(
        self,
        *,
        project_id: uuid.UUID,
        workflow_run_id: uuid.UUID,
        export_version: int,
        export_digest: str,
        intended_use: str,
    ) -> ReviewCase | None:
        stmt = (
            select(ReviewCase)
            .where(
                ReviewCase.project_id == project_id,
                ReviewCase.workflow_run_id == workflow_run_id,
                ReviewCase.export_version == export_version,
                ReviewCase.export_digest == export_digest,
                ReviewCase.intended_use == intended_use,
                ReviewCase.review_status != "superseded",
            )
            .order_by(ReviewCase.created_at.desc())
        )
        return self._db.scalars(stmt).first()

    def list_review_cases(
        self,
        *,
        project_id: uuid.UUID | None = None,
        workflow_run_id: uuid.UUID | None = None,
        review_status: str | None = None,
    ) -> list[ReviewCase]:
        stmt = select(ReviewCase)
        if project_id is not None:
            stmt = stmt.where(ReviewCase.project_id == project_id)
        if workflow_run_id is not None:
            stmt = stmt.where(ReviewCase.workflow_run_id == workflow_run_id)
        if review_status is not None:
            stmt = stmt.where(ReviewCase.review_status == review_status)
        stmt = stmt.order_by(ReviewCase.updated_at.desc(), ReviewCase.created_at.desc())
        return list(self._db.scalars(stmt).all())

    def add_decision(self, decision: ReviewDecision) -> ReviewDecision:
        self._db.add(decision)
        self._db.flush()
        return decision

    def list_decisions(self, review_case_id: uuid.UUID) -> list[ReviewDecision]:
        stmt = (
            select(ReviewDecision)
            .where(ReviewDecision.review_case_id == review_case_id)
            .order_by(ReviewDecision.created_at.asc())
        )
        return list(self._db.scalars(stmt).all())

    def add_rights_review(self, rr: RightsReview) -> RightsReview:
        self._db.add(rr)
        self._db.flush()
        return rr

    def list_rights_reviews(self, review_case_id: uuid.UUID) -> list[RightsReview]:
        stmt = (
            select(RightsReview)
            .where(RightsReview.review_case_id == review_case_id)
            .order_by(RightsReview.provider.asc(), RightsReview.provider_item_id.asc())
        )
        return list(self._db.scalars(stmt).all())

    def add_release_record(self, record: ReleaseRecord) -> ReleaseRecord:
        self._db.add(record)
        self._db.flush()
        return record

    def get_release_record(self, release_id: uuid.UUID) -> ReleaseRecord | None:
        return self._db.get(ReleaseRecord, release_id)

    def find_release_record(
        self,
        *,
        project_id: uuid.UUID,
        workflow_run_id: uuid.UUID,
        export_version: int,
        export_digest: str,
        intended_use: str,
    ) -> ReleaseRecord | None:
        stmt = select(ReleaseRecord).where(
            ReleaseRecord.project_id == project_id,
            ReleaseRecord.workflow_run_id == workflow_run_id,
            ReleaseRecord.export_version == export_version,
            ReleaseRecord.export_digest == export_digest,
            ReleaseRecord.intended_use == intended_use,
        )
        return self._db.scalars(stmt).first()

    def list_release_records(
        self,
        *,
        project_id: uuid.UUID | None = None,
        workflow_run_id: uuid.UUID | None = None,
    ) -> list[ReleaseRecord]:
        stmt = select(ReleaseRecord)
        if project_id is not None:
            stmt = stmt.where(ReleaseRecord.project_id == project_id)
        if workflow_run_id is not None:
            stmt = stmt.where(ReleaseRecord.workflow_run_id == workflow_run_id)
        stmt = stmt.order_by(ReleaseRecord.created_at.desc())
        return list(self._db.scalars(stmt).all())

    def add_audit_event(self, event: AuditEvent) -> AuditEvent:
        self._db.add(event)
        self._db.flush()
        return event

    def list_audit_events(self, review_case_id: uuid.UUID) -> list[AuditEvent]:
        stmt = (
            select(AuditEvent)
            .where(AuditEvent.review_case_id == review_case_id)
            .order_by(AuditEvent.created_at.asc())
        )
        return list(self._db.scalars(stmt).all())

