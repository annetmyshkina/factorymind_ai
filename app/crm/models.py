"""PostgreSQL-backed синхронизация критических инцидентов с CRM-задачами."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.types import UTCDateTime


class CRMTaskSync(Base):
    """Один цикл внешней CRM-задачи для критического инцидента."""

    __tablename__ = "crm_task_syncs"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('bitrix24', 'amocrm')",
            name="ck_crm_task_syncs_provider",
        ),
        CheckConstraint(
            "desired_state IN ('active', 'completed')",
            name="ck_crm_task_syncs_desired_state",
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'active', 'completed', 'failed')",
            name="ck_crm_task_syncs_status",
        ),
        CheckConstraint(
            "attempt_count >= 0 AND max_attempts > 0 AND attempt_count <= max_attempts",
            name="ck_crm_task_syncs_attempts",
        ),
        CheckConstraint(
            "(status = 'running' AND worker_id IS NOT NULL "
            "AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (status <> 'running' AND worker_id IS NULL "
            "AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="ck_crm_task_syncs_lease_state",
        ),
        CheckConstraint(
            "(status = 'active' AND external_task_id IS NOT NULL) "
            "OR status <> 'active'",
            name="ck_crm_task_syncs_external_task",
        ),
        CheckConstraint(
            "(status = 'completed' AND completed_at IS NOT NULL) "
            "OR (status <> 'completed' AND completed_at IS NULL)",
            name="ck_crm_task_syncs_completed_state",
        ),
        UniqueConstraint(
            "provider",
            "trigger_event_id",
            name="uq_crm_task_syncs_provider_trigger",
        ),
        Index(
            "uq_crm_task_syncs_active_provider_incident",
            "provider",
            "incident_id",
            unique=True,
            postgresql_where=text("desired_state = 'active'"),
            sqlite_where=text("desired_state = 'active'"),
        ),
        Index(
            "ix_crm_task_syncs_status_retry",
            "status",
            "next_retry_at",
        ),
        Index(
            "ix_crm_task_syncs_status_lease",
            "status",
            "lease_expires_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    incident_id: Mapped[int] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    trigger_event_id: Mapped[int] = mapped_column(
        ForeignKey("incident_events.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    completion_event_id: Mapped[int | None] = mapped_column(
        ForeignKey("incident_events.id", ondelete="SET NULL"),
        nullable=True,
    )
    payload: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False)
    desired_state: Mapped[str] = mapped_column(
        String(20),
        default="active",
        server_default="active",
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        default="pending",
        server_default="pending",
        nullable=False,
    )
    external_task_id: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )
    worker_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    lease_token: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer,
        default=0,
        server_default="0",
        nullable=False,
    )
    max_attempts: Mapped[int] = mapped_column(
        Integer,
        default=3,
        server_default="3",
        nullable=False,
    )
    next_retry_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )
