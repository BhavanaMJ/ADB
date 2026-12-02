"""Path resolution, slug validation, and path traversal protection."""

import re
from pathlib import Path

from app.storage.exceptions import InvalidSlugError, PathTraversalError

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
RESERVED_SLUGS = frozenset({"_archived", ".", ".."})


def sanitize_slug(raw_name: str) -> str:
    """Convert an arbitrary project name into a safe lowercase hyphenated slug."""
    normalized = re.sub(r"[^a-z0-9]+", "-", raw_name.strip().lower()).strip("-")
    if not normalized or normalized in RESERVED_SLUGS:
        raise InvalidSlugError(f"Cannot derive a valid project slug from {raw_name!r}")
    return normalized[:200].rstrip("-")


def validate_slug(slug: str) -> str:
    """Validate that a slug is strictly safe for filesystem directory naming."""
    if not slug or slug in RESERVED_SLUGS or not SLUG_PATTERN.match(slug):
        raise InvalidSlugError(
            f"Invalid project slug {slug!r}: must match {SLUG_PATTERN.pattern}"
        )
    return slug


class PathManager:
    """Resolves and validates filesystem paths within the configured storage root."""

    def __init__(self, base_projects_dir: Path) -> None:
        self._base_dir = base_projects_dir.resolve()

    @property
    def base_dir(self) -> Path:
        """Return the resolved base projects directory."""
        return self._base_dir

    def get_project_root(self, project_slug: str) -> Path:
        """Return the resolved root directory for a validated project slug."""
        safe_slug = validate_slug(project_slug)
        project_root = (self._base_dir / safe_slug).resolve()
        try:
            project_root.relative_to(self._base_dir)
        except ValueError as exc:
            raise PathTraversalError(
                f"Project root {project_root} escapes base storage {self._base_dir}"
            ) from exc
        return project_root

    def resolve_safe_path(self, project_slug: str, relative_path: str) -> Path:
        """Resolve a relative path inside a project workspace, blocking traversal."""
        if not relative_path:
            return self.get_project_root(project_slug)

        candidate = Path(relative_path)
        if candidate.is_absolute():
            raise PathTraversalError(
                f"Absolute paths are not permitted: {relative_path!r}"
            )

        project_root = self.get_project_root(project_slug)
        resolved = (project_root / candidate).resolve()
        try:
            resolved.relative_to(project_root)
        except ValueError as exc:
            raise PathTraversalError(
                f"Path {relative_path!r} escapes project workspace {project_slug!r}"
            ) from exc
        return resolved

    def get_archive_dir(self) -> Path:
        """Return the archive directory for soft-deleted project workspaces."""
        return (self._base_dir / "_archived").resolve()


def workflow_artifact_prefix(workflow_id: str | None) -> str:
    """Return workflow-scoped relative path prefix, or '' for standalone invocations."""
    if workflow_id and workflow_id != "standalone":
        safe_id = re.sub(r"[^a-zA-Z0-9._-]+", "-", workflow_id).strip("-")
        if safe_id:
            return f"workflows/{safe_id}/"
    return ""
