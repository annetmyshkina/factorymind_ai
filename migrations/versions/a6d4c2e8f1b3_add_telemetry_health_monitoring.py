"""add telemetry health monitoring

Revision ID: a6d4c2e8f1b3
Revises: 7b2e6a9c1d4f
Create Date: 2026-11-29 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.types import UTCDateTime

revision: str = "a6d4c2e8f1b3"
down_revision: str | Sequence[str] | None = "7b2e6a9c1d4f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add server receive time, per-equipment policy and outage journal."""
    op.add_column(
        "equipment",
        sa.Column("telemetry_stale_after_seconds", sa.Integer(), nullable=True),
    )
    op.add_column(
        "equipment",
        sa.Column(
            "telemetry_monitoring_started_at",
            UTCDateTime(),
            nullable=True,
        ),
    )
    op.create_check_constraint(
        "ck_equipment_telemetry_health_policy",
        "equipment",
        "(telemetry_stale_after_seconds IS NULL "
        "AND telemetry_monitoring_started_at IS NULL) OR "
        "(telemetry_stale_after_seconds >= 10 "
        "AND telemetry_monitoring_started_at IS NOT NULL)",
    )

    op.add_column(
        "equipment_telemetry",
        sa.Column("received_at", UTCDateTime(), nullable=True),
    )
    op.execute(
        "UPDATE equipment_telemetry SET received_at = measured_at "
        "WHERE received_at IS NULL",
    )
    op.alter_column(
        "equipment_telemetry",
        "received_at",
        existing_type=UTCDateTime(),
        nullable=False,
        server_default=sa.text("now()"),
    )
    op.create_index(
        "ix_equipment_telemetry_equipment_received",
        "equipment_telemetry",
        ["equipment_id", "received_at"],
        unique=False,
    )

    op.create_table(
        "telemetry_outages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("equipment_id", sa.Integer(), nullable=False),
        sa.Column("started_at", UTCDateTime(), nullable=False),
        sa.Column(
            "detected_at",
            UTCDateTime(),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("last_telemetry_at", UTCDateTime(), nullable=True),
        sa.Column("resolved_at", UTCDateTime(), nullable=True),
        sa.Column("resolution_reason", sa.String(length=32), nullable=True),
        sa.Column("resolution_telemetry_id", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "resolution_reason IS NULL OR resolution_reason IN "
            "('telemetry_received', 'monitoring_disabled', "
            "'equipment_deactivated', 'policy_reconfigured')",
            name="ck_telemetry_outages_resolution_reason",
        ),
        sa.CheckConstraint(
            "(resolved_at IS NULL AND resolution_reason IS NULL "
            "AND resolution_telemetry_id IS NULL) OR "
            "(resolved_at IS NOT NULL AND resolution_reason IS NOT NULL)",
            name="ck_telemetry_outages_resolution_state",
        ),
        sa.ForeignKeyConstraint(
            ["equipment_id"],
            ["equipment.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["resolution_telemetry_id"],
            ["equipment_telemetry.id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_telemetry_outages_equipment_id",
        "telemetry_outages",
        ["equipment_id"],
        unique=False,
    )
    op.create_index(
        "uq_telemetry_outages_active_equipment",
        "telemetry_outages",
        ["equipment_id"],
        unique=True,
        postgresql_where=sa.text("resolved_at IS NULL"),
    )


def downgrade() -> None:
    """Remove telemetry health monitoring."""
    op.drop_index(
        "uq_telemetry_outages_active_equipment",
        table_name="telemetry_outages",
    )
    op.drop_index(
        "ix_telemetry_outages_equipment_id",
        table_name="telemetry_outages",
    )
    op.drop_table("telemetry_outages")
    op.drop_index(
        "ix_equipment_telemetry_equipment_received",
        table_name="equipment_telemetry",
    )
    op.drop_column("equipment_telemetry", "received_at")
    op.drop_constraint(
        "ck_equipment_telemetry_health_policy",
        "equipment",
        type_="check",
    )
    op.drop_column("equipment", "telemetry_monitoring_started_at")
    op.drop_column("equipment", "telemetry_stale_after_seconds")
