"""FastAPI routes for Phase 6 human review, rights verification, and release governance."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    ALL_PROJECT_ROLES,
    REVIEW_ROLES,
    get_current_user,
    require_csrf,
    require_project_role,
)
from app.auth.service import AuthService
from app.database.models.auth import SystemRole, User
from app.database.session import get_db
from app.reviews import (
    EvidenceIntegrityError,
    GateBlockedError,
    GovernanceError,
    GovernanceStorageError,
    ReleaseConflictError,
    ReviewGovernanceService,
    ReviewNotFoundError,
    ReviewValidationError,
)
from app.reviews.models import (
    AuditEventResponse,
    ChatGPTFindingDispositionRequest,
    GateEvaluationResponse,
    QualityDecisionRequest,
    ReleaseApprovalRequest,
    ReleaseRecordResponse,
    ReleaseWithdrawRequest,
    ReviewCaseCreateRequest,
    ReviewCaseResponse,
    RightsDecisionsRequest,
    VerifiedEvidenceBundle,
)
from app.storage import StorageService, get_storage_service

router = APIRouter(tags=["reviews"])


def get_review_service(
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> ReviewGovernanceService:
    """FastAPI dependency constructing ReviewGovernanceService."""
    return ReviewGovernanceService(db=db, storage=storage)


def _handle_governance_error(exc: GovernanceError) -> HTTPException:
    if isinstance(exc, ReviewNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, (ReviewValidationError, EvidenceIntegrityError)):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if isinstance(exc, (GateBlockedError, ReleaseConflictError)):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, GovernanceStorageError):
        return HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/reviews",
    response_model=ReviewCaseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create or idempotently retrieve a review case for an immutable export version",
)
def create_review_case(
    payload: ReviewCaseCreateRequest,
    actor: User = Depends(require_csrf),
    db: Session = Depends(get_db),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReviewCaseResponse:
    try:
        proj_uuid = uuid.UUID(payload.project_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid project_id"
        ) from exc
    if actor.system_role != SystemRole.ADMIN.value:
        role = AuthService(db).get_effective_project_role(actor, proj_uuid)
        if role not in REVIEW_ROLES:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Reviewer or Project Owner privileges required.",
            )
    try:
        return service.create_review_case(payload, actor_user=actor)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.get(
    "/reviews",
    response_model=list[ReviewCaseResponse],
    summary="List review cases with optional project, workflow, and status filters",
)
def list_review_cases(
    project_id: uuid.UUID | None = Query(default=None),
    workflow_run_id: uuid.UUID | None = Query(default=None),
    review_status: str | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> list[ReviewCaseResponse]:
    auth_svc = AuthService(db)
    if (
        project_id is not None
        and current_user.system_role != SystemRole.ADMIN.value
        and auth_svc.get_effective_project_role(current_user, project_id) is None
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to project reviews.",
        )
    allowed = auth_svc.get_user_project_ids(current_user)
    return service.list_review_cases(
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        review_status=review_status,
        allowed_project_ids=allowed,
    )


@router.get(
    "/reviews/{review_id}",
    response_model=ReviewCaseResponse,
    summary="Retrieve a review case and its current summary and blockers",
)
def get_review_case(
    review_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReviewCaseResponse:
    try:
        return service.get_review_case(review_id)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.get(
    "/reviews/{review_id}/evidence",
    response_model=VerifiedEvidenceBundle,
    summary="Retrieve cryptographically verified evidence for a review case",
)
def get_review_evidence(
    review_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> VerifiedEvidenceBundle:
    try:
        return service.get_evidence(review_id)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.post(
    "/reviews/{review_id}/quality-decision",
    response_model=ReviewCaseResponse,
    summary="Record an append-only human quality review decision",
)
def record_quality_decision(
    review_id: uuid.UUID,
    payload: QualityDecisionRequest,
    actor: User = Depends(require_project_role(REVIEW_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReviewCaseResponse:
    try:
        return service.record_quality_decision(review_id, payload, actor_user=actor)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.post(
    "/reviews/{review_id}/rights-decisions",
    response_model=ReviewCaseResponse,
    summary="Record per-source commercial-use and redistribution rights decisions",
)
def record_rights_decisions(
    review_id: uuid.UUID,
    payload: RightsDecisionsRequest,
    actor: User = Depends(require_project_role(REVIEW_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReviewCaseResponse:
    try:
        return service.record_rights_decisions(review_id, payload, actor_user=actor)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.post(
    "/reviews/{review_id}/chatgpt-dispositions",
    response_model=ReviewCaseResponse,
    summary="Record human disposition on an imported ChatGPT review finding",
)
def record_chatgpt_finding_disposition(
    review_id: uuid.UUID,
    payload: ChatGPTFindingDispositionRequest,
    actor: User = Depends(require_project_role(REVIEW_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReviewCaseResponse:
    try:
        return service.record_chatgpt_finding_disposition(review_id, payload, actor_user=actor)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.get(
    "/reviews/{review_id}/gates",
    response_model=GateEvaluationResponse,
    summary="Evaluate all server-side release gates for a review case",
)
def evaluate_release_gates(
    review_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> GateEvaluationResponse:
    try:
        return service.evaluate_gates(review_id)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.post(
    "/reviews/{review_id}/release-approval",
    response_model=ReleaseRecordResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Record explicit release approval and freeze an immutable release snapshot",
)
def approve_release(
    review_id: uuid.UUID,
    payload: ReleaseApprovalRequest,
    actor: User = Depends(require_project_role(REVIEW_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReleaseRecordResponse:
    try:
        return service.approve_release(review_id, payload, actor_user=actor)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.get(
    "/reviews/{review_id}/audit",
    response_model=list[AuditEventResponse],
    summary="Retrieve append-only governance audit history for a review case",
)
def get_review_audit_history(
    review_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> list[AuditEventResponse]:
    try:
        return service.get_audit_history(review_id)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.get(
    "/releases",
    response_model=list[ReleaseRecordResponse],
    summary="List immutable release governance records",
)
def list_releases(
    project_id: uuid.UUID | None = Query(default=None),
    workflow_run_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> list[ReleaseRecordResponse]:
    auth_svc = AuthService(db)
    if (
        project_id is not None
        and current_user.system_role != SystemRole.ADMIN.value
        and auth_svc.get_effective_project_role(current_user, project_id) is None
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied to project releases.",
        )
    allowed = auth_svc.get_user_project_ids(current_user)
    return service.list_releases(
        project_id=project_id,
        workflow_run_id=workflow_run_id,
        allowed_project_ids=allowed,
    )


@router.get(
    "/releases/{release_id}",
    response_model=ReleaseRecordResponse,
    summary="Retrieve a release record and verify its immutable snapshot checksum",
)
def get_release(
    release_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReleaseRecordResponse:
    try:
        return service.get_release(release_id)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc


@router.post(
    "/releases/{release_id}/withdraw",
    response_model=ReleaseRecordResponse,
    summary="Record a release withdrawal event without deleting the original release snapshot",
)
def withdraw_release(
    release_id: uuid.UUID,
    payload: ReleaseWithdrawRequest,
    actor: User = Depends(require_project_role(REVIEW_ROLES)),
    service: ReviewGovernanceService = Depends(get_review_service),
) -> ReleaseRecordResponse:
    try:
        return service.withdraw_release(release_id, payload, actor_user=actor)
    except GovernanceError as exc:
        raise _handle_governance_error(exc) from exc
