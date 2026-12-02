"""Usage and cost tracking for LLM requests."""

from app.llm.schemas import UsageRecord


class UsageTracker:
    """Tracks LLM request outcomes, token counts, and verified costs."""

    def __init__(self) -> None:
        self._records: list[UsageRecord] = []

    def record(self, entry: UsageRecord) -> None:
        """Append a usage audit record."""
        self._records.append(entry)

    def list_records(self, *, project_id: str | None = None) -> list[UsageRecord]:
        """Return recorded usage entries, optionally filtered by project ID."""
        if project_id is None:
            return list(self._records)
        return [r for r in self._records if r.project_id == project_id]

    def total_verified_cost(self, *, project_id: str | None = None) -> float:
        """Sum estimated costs only where reliable pricing data was recorded."""
        records = self.list_records(project_id=project_id)
        return sum(r.estimated_cost for r in records if r.estimated_cost is not None)

    def has_unpriced_paid_usage(self, *, project_id: str | None = None) -> bool:
        """Return True if any successful paid request lacked verified cost data."""
        records = self.list_records(project_id=project_id)
        return any(
            r.status == "success" and r.is_paid and r.estimated_cost is None
            for r in records
        )
