"""Транзакционное создание CRM-синхронизаций из состояния инцидента."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.crm.models import CRMTaskSync
from app.equipment.models import Equipment
from app.incidents.models import Incident, IncidentEvent

ACTIVE_INCIDENT_STATUSES = frozenset({"open", "in_progress"})
_ADVISORY_LOCK_NAMESPACE = 0x464D4352  # "FMCR" в пределах PostgreSQL int4


def _lock_incident(db: Session, incident_id: int) -> None:
    """Сериализует CRM-переходы одного инцидента в PostgreSQL-транзакции."""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :incident_id)"),
        {"namespace": _ADVISORY_LOCK_NAMESPACE, "incident_id": incident_id},
    )


def enabled_crm_providers() -> tuple[str, ...]:
    providers: list[str] = []
    if settings.bitrix24_enabled:
        providers.append("bitrix24")
    if settings.amocrm_enabled:
        providers.append("amocrm")
    return tuple(providers)


def enqueue_critical_state(
    db: Session,
    *,
    incident: Incident,
    event: IncidentEvent,
) -> list[CRMTaskSync]:
    """Создаёт новый цикл задач во всех включённых CRM без commit."""
    if (
        incident.severity != "critical"
        or incident.status not in ACTIVE_INCIDENT_STATUSES
    ):
        return []
    providers = enabled_crm_providers()
    if not providers:
        return []

    _lock_incident(db, incident.id)
    db.flush()
    active_providers = set(
        db.scalars(
            select(CRMTaskSync.provider).where(
                CRMTaskSync.incident_id == incident.id,
                CRMTaskSync.desired_state == "active",
            ),
        ),
    )
    equipment = db.get(Equipment, incident.equipment_id)
    if equipment is None:
        raise RuntimeError("Оборудование инцидента не найдено")

    deadline = datetime.now(UTC) + timedelta(
        minutes=settings.crm_task_deadline_minutes,
    )
    created: list[CRMTaskSync] = []
    for provider in providers:
        if provider in active_providers:
            continue
        item = CRMTaskSync(
            provider=provider,
            incident_id=incident.id,
            trigger_event_id=event.id,
            payload={
                "incident_id": incident.id,
                "equipment_id": equipment.id,
                "equipment_code": equipment.code,
                "equipment_name": equipment.name,
                "location": equipment.location,
                "title": incident.title,
                "description": incident.description,
                "severity": incident.severity,
                "status": incident.status,
                "deadline": deadline.isoformat(),
            },
            max_attempts=settings.crm_max_attempts,
        )
        db.add(item)
        created.append(item)
    db.flush()
    return created


def request_task_completion(
    db: Session,
    *,
    incident: Incident,
    event: IncidentEvent,
) -> int:
    """Переводит все открытые CRM-циклы инцидента к completed без commit."""
    _lock_incident(db, incident.id)
    db.flush()
    items = list(
        db.scalars(
            select(CRMTaskSync).where(
                CRMTaskSync.incident_id == incident.id,
                CRMTaskSync.desired_state == "active",
            ),
        ),
    )
    for item in items:
        item.desired_state = "completed"
        item.completion_event_id = event.id
        if (
            item.status == "pending"
            and item.external_task_id is None
            and item.attempt_count == 0
        ):
            # Внешнего вызова ещё не было: не создаём уже неактуальную задачу
            # только ради немедленного завершения.
            item.status = "completed"
            item.completed_at = datetime.now(UTC)
            item.next_retry_at = None
            item.error = None
        elif item.status == "active":
            item.status = "pending"
            item.attempt_count = 0
            item.next_retry_at = None
            item.error = None
    return len(items)
