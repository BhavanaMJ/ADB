"""add enable_targeted_regeneration to workflow_runs

Revision ID: 3da439239ad1
Revises: fcf55dd95cc9
Create Date: 2026-12-03 19:20:43.032727

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "3da439239ad1"
down_revision: str | Sequence[str] | None = "fcf55dd95cc9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema without recreating workflow_runs (preserves CASCADE children)."""
    op.add_column(
        "workflow_runs",
        sa.Column(
            "enable_targeted_regeneration",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("workflow_runs", "enable_targeted_regeneration")
