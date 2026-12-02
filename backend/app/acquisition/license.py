"""Conservative, non-legal-advice license evidence classification."""

from app.acquisition.models import LicenseEvidenceStatus, SourceLicenseEvidence

_CONSERVATIVE_CLASSIFICATIONS: dict[str, str] = {
    "cc0": (
        "Source-reported CC0 public-domain dedication; "
        "still requires rights and jurisdiction review."
    ),
    "pdm": "Source-reported Public Domain Mark; requires rights and jurisdiction review.",
    "by": "Source-reported CC BY license; attribution conditions apply and require review.",
    "cc-by": "Source-reported CC BY license; attribution conditions apply and require review.",
    "by-sa": (
        "Source-reported CC BY-SA license; attribution and share-alike conditions apply."
    ),
    "cc-by-sa": (
        "Source-reported CC BY-SA license; attribution and share-alike conditions apply."
    ),
    "by-nc": "Source-reported CC BY-NC license; non-commercial restriction reported.",
    "cc-by-nc": "Source-reported CC BY-NC license; non-commercial restriction reported.",
    "by-nd": "Source-reported CC BY-ND license; no-derivatives restriction reported.",
    "cc-by-nd": "Source-reported CC BY-ND license; no-derivatives restriction reported.",
    "by-nc-sa": (
        "Source-reported CC BY-NC-SA license; non-commercial and share-alike restrictions reported."
    ),
    "by-nc-nd": (
        "Source-reported CC BY-NC-ND license; "
        "non-commercial and no-derivatives restrictions reported."
    ),
}


def _normalize_license_token(raw_id: str | None) -> str:
    if not raw_id:
        return ""
    return raw_id.strip().lower().replace("_", "-").replace(" ", "-")


def classify_license_evidence(
    *,
    reported_license_id: str | None,
    reported_license_url: str | None,
    attribution_text: str | None,
) -> SourceLicenseEvidence:
    """Classify source-reported license metadata conservatively without legal verification."""
    norm_id = _normalize_license_token(reported_license_id)
    clean_url = (reported_license_url or "").strip() or None
    clean_attr = (attribution_text or "").strip() or None

    if not norm_id and not clean_url:
        return SourceLicenseEvidence(
            reported_license_id=None,
            reported_license_url=None,
            attribution_text=clean_attr,
            license_evidence_status=LicenseEvidenceStatus.UNKNOWN,
            classification_summary="No license metadata reported; manual rights review required.",
            rights_review_required=True,
            commercial_ready=False,
            release_ready=False,
        )

    # Detect obvious contradiction between reported ID and Creative Commons URL path.
    if norm_id and clean_url and "creativecommons.org/licenses/" in clean_url.lower():
        url_lower = clean_url.lower()
        if "by-nc" in norm_id and "/by/" in url_lower and "/by-nc" not in url_lower:
            return SourceLicenseEvidence(
                reported_license_id=reported_license_id,
                reported_license_url=clean_url,
                attribution_text=clean_attr,
                license_evidence_status=LicenseEvidenceStatus.CONFLICTING,
                classification_summary=(
                    "Conflicting license evidence between identifier and license URL; "
                    "manual rights review required."
                ),
                rights_review_required=True,
                commercial_ready=False,
                release_ready=False,
            )

    summary = _CONSERVATIVE_CLASSIFICATIONS.get(
        norm_id,
        (
            f"Source-reported license ({reported_license_id or clean_url}); "
            "not legally verified and requires manual rights review."
        ),
    )
    return SourceLicenseEvidence(
        reported_license_id=reported_license_id.strip() if reported_license_id else None,
        reported_license_url=clean_url,
        attribution_text=clean_attr,
        license_evidence_status=LicenseEvidenceStatus.REPORTED,
        classification_summary=summary,
        rights_review_required=True,
        commercial_ready=False,
        release_ready=False,
    )
