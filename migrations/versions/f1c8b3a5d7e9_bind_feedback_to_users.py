"""bind authenticated feedback to stable user identities

Revision ID: f1c8b3a5d7e9
Revises: d8f2a4c6e9b1
Create Date: 2026-12-11 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f1c8b3a5d7e9"
down_revision: str | Sequence[str] | None = "d8f2a4c6e9b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Keep legacy feedback and identify new authenticated ratings by user."""
    op.add_column(
        "incident_analysis_feedback",
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_incident_analysis_feedback_created_by_user",
        "incident_analysis_feedback",
        "users",
        ["created_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_unique_constraint(
        "uq_incident_analysis_feedback_analysis_user",
        "incident_analysis_feedback",
        ["analysis_id", "created_by_user_id"],
    )


def downgrade() -> None:
    """Return to actor-only feedback attribution."""
    op.drop_constraint(
        "uq_incident_analysis_feedback_analysis_user",
        "incident_analysis_feedback",
        type_="unique",
    )
    op.drop_constraint(
        "fk_incident_analysis_feedback_created_by_user",
        "incident_analysis_feedback",
        type_="foreignkey",
    )
    op.drop_column("incident_analysis_feedback", "created_by_user_id")
