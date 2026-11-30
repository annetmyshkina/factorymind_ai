"""add crm task syncs

Revision ID: c3e7a1d9b5f2
Revises: a6d4c2e8f1b3
Create Date: 2026-11-30 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.types import UTCDateTime

revision: str = "c3e7a1d9b5f2"
down_revision: str | Sequence[str] | None = "a6d4c2e8f1b3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create leased state machine for Bitrix24 and amoCRM tasks."""
    op.create_table(
        "crm_task_syncs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("incident_id", sa.Integer(), nullable=False),
        sa.Column("trigger_event_id", sa.Integer(), nullable=False),
        sa.Column("completion_event_id", sa.Integer(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "desired_state",
            sa.String(length=20),
            server_default="active",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("external_task_id", sa.String(length=100), nullable=True),
        sa.Column("worker_id", sa.String(length=200), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", UTCDateTime(), nullable=True),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            server_default="3",
            nullable=False,
        ),
        sa.Column("next_retry_at", UTCDateTime(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            UTCDateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            UTCDateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", UTCDateTime(), nullable=True),
        sa.CheckConstraint(
            "provider IN ('bitrix24', 'amocrm')",
            name="ck_crm_task_syncs_provider",
        ),
        sa.CheckConstraint(
            "desired_state IN ('active', 'completed')",
            name="ck_crm_task_syncs_desired_state",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'active', 'completed', 'failed')",
            name="ck_crm_task_syncs_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0 AND max_attempts > 0 AND attempt_count <= max_attempts",
            name="ck_crm_task_syncs_attempts",
        ),
        sa.CheckConstraint(
            "(status = 'running' AND worker_id IS NOT NULL "
            "AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND worker_id IS NULL "
            "AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_crm_task_syncs_lease_state",
        ),
        sa.CheckConstraint(
            "(status = 'active' AND external_task_id IS NOT NULL) "
            "OR status <> 'active'",
            name="ck_crm_task_syncs_external_task",
        ),
        sa.CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL) "
            "OR (status <> 'completed' AND completed_at IS NULL)",
            name="ck_crm_task_syncs_completed_state",
        ),
        sa.ForeignKeyConstraint(
            ["completion_event_id"],
            ["incident_events.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["trigger_event_id"],
            ["incident_events.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "provider",
            "trigger_event_id",
            name="uq_crm_task_syncs_provider_trigger",
        ),
    )
    op.create_index(
        "ix_crm_task_syncs_incident_id",
        "crm_task_syncs",
        ["incident_id"],
        unique=False,
    )
    op.create_index(
        "ix_crm_task_syncs_trigger_event_id",
        "crm_task_syncs",
        ["trigger_event_id"],
        unique=False,
    )
    op.create_index(
        "uq_crm_task_syncs_active_provider_incident",
        "crm_task_syncs",
        ["provider", "incident_id"],
        unique=True,
        postgresql_where=sa.text("desired_state = 'active'"),
        sqlite_where=sa.text("desired_state = 'active'"),
    )
    op.create_index(
        "ix_crm_task_syncs_status_retry",
        "crm_task_syncs",
        ["status", "next_retry_at"],
        unique=False,
    )
    op.create_index(
        "ix_crm_task_syncs_status_lease",
        "crm_task_syncs",
        ["status", "lease_expires_at"],
        unique=False,
    )


def downgrade() -> None:
    """Remove CRM task synchronization state."""
    op.drop_index("ix_crm_task_syncs_status_lease", table_name="crm_task_syncs")
    op.drop_index("ix_crm_task_syncs_status_retry", table_name="crm_task_syncs")
    op.drop_index(
        "uq_crm_task_syncs_active_provider_incident",
        table_name="crm_task_syncs",
    )
    op.drop_index(
        "ix_crm_task_syncs_trigger_event_id",
        table_name="crm_task_syncs",
    )
    op.drop_index("ix_crm_task_syncs_incident_id", table_name="crm_task_syncs")
    op.drop_table("crm_task_syncs")
