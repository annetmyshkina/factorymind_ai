"""remove unused deviation resolution

Revision ID: d8f2a4c6e9b1
Revises: c3e7a1d9b5f2
Create Date: 2026-12-02 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d8f2a4c6e9b1"
down_revision: str | Sequence[str] | None = "c3e7a1d9b5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Remove a flag that had no domain transitions or consumers."""
    op.drop_column("equipment_deviations", "is_resolved")


def downgrade() -> None:
    """Restore the legacy flag for rollback compatibility."""
    op.add_column(
        "equipment_deviations",
        sa.Column(
            "is_resolved",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
