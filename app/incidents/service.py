from datetime import UTC, datetime

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.crm.service import enqueue_critical_state, request_task_completion
from app.incidents.models import (
    Incident,
    IncidentDeviation,
    IncidentEvent,
)
from app.monitoring.models import EquipmentDeviation
from app.notifications.service import enqueue_created_incident, enqueue_final_status
from app.observability.metrics import observe_incident_created

logger = structlog.get_logger(__name__)


ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "open": {"in_progress", "closed"},
    "in_progress": {"resolved", "open", "closed"},
    "resolved": {"closed", "in_progress"},
    "closed": {"open"},
}


class InvalidTransitionError(ValueError):
    """Недопустимый переход статуса инцидента."""


class DeviationNotFoundError(ValueError):
    """Отклонение для привязки к инциденту не найдено."""


class DeviationEquipmentMismatchError(ValueError):
    """Отклонение относится к другому оборудованию."""


def add_incident(
    db: Session,
    *,
    equipment_id: int,
    title: str,
    description: str | None = None,
    severity: str = "medium",
    assigned_to: str | None = None,
    source: str = "manual",
    actor: str | None = None,
) -> Incident:
    """Добавляет инцидент и событие 'created' в сессию без commit."""
    incident = Incident(
        equipment_id=equipment_id,
        title=title,
        description=description,
        severity=severity,
        assigned_to=assigned_to,
        status="open",
    )
    db.add(incident)
    db.flush()

    event = IncidentEvent(
        incident_id=incident.id,
        event_type="created",
        payload={
            "severity": severity,
            "title": title,
            "source": source,
            "actor": actor or "system",
        },
    )
    db.add(event)
    db.flush()
    enqueue_critical_state(db, incident=incident, event=event)
    if source == "automatic":
        enqueue_created_incident(db, incident=incident, event=event)
    return incident


def create_incident(
    db: Session,
    *,
    equipment_id: int,
    title: str,
    description: str | None = None,
    severity: str = "medium",
    assigned_to: str | None = None,
    actor: str | None = None,
) -> Incident:
    """Создаёт инцидент и фиксирует транзакцию."""
    incident = add_incident(
        db,
        equipment_id=equipment_id,
        title=title,
        description=description,
        severity=severity,
        assigned_to=assigned_to,
        actor=actor,
    )
    db.commit()
    observe_incident_created(source="manual", severity=severity)
    db.refresh(incident)

    logger.info(
        "incident_created",
        incident_id=incident.id,
        equipment_id=equipment_id,
        severity=severity,
    )
    return incident


def change_status(
    db: Session,
    incident: Incident,
    new_status: str,
    actor: str | None = None,
) -> Incident:
    """Меняет статус и добавляет событие в сессию без commit."""
    if new_status == incident.status:
        return incident

    if new_status not in ALLOWED_TRANSITIONS.get(incident.status, set()):
        logger.warning(
            "incident_invalid_transition",
            incident_id=incident.id,
            from_status=incident.status,
            to_status=new_status,
        )
        raise InvalidTransitionError(
            f"Недопустимый переход: {incident.status} → {new_status}",
        )

    old_status = incident.status
    incident.status = new_status

    if new_status == "resolved":
        incident.resolved_at = datetime.now(UTC)
    elif new_status in {"open", "in_progress"}:
        incident.resolved_at = None

    event = IncidentEvent(
        incident_id=incident.id,
        event_type="status_changed",
        payload={
            "from": old_status,
            "to": new_status,
            "actor": actor or "system",
        },
    )
    db.add(event)
    db.flush()
    enqueue_final_status(db, incident=incident, event=event)
    if new_status in {"resolved", "closed"}:
        request_task_completion(db, incident=incident, event=event)
    elif old_status in {"resolved", "closed"}:
        enqueue_critical_state(db, incident=incident, event=event)

    return incident


def change_severity(
    db: Session,
    incident: Incident,
    new_severity: str,
    actor: str | None = None,
) -> Incident:
    """Меняет severity, пишет аудит и синхронизирует critical CRM-задачи."""
    old_severity = incident.severity
    if old_severity == new_severity:
        return incident
    incident.severity = new_severity
    event = IncidentEvent(
        incident_id=incident.id,
        event_type="severity_changed",
        payload={
            "from": old_severity,
            "to": new_severity,
            "actor": actor or "system",
        },
    )
    db.add(event)
    db.flush()
    if old_severity == "critical":
        request_task_completion(db, incident=incident, event=event)
    elif new_severity == "critical":
        enqueue_critical_state(db, incident=incident, event=event)
    return incident


def assign(
    db: Session,
    incident: Incident,
    assignee: str | None,
    actor: str | None = None,
) -> Incident:
    """Назначает/снимает исполнителя и добавляет событие без commit."""
    old = incident.assigned_to
    if old == assignee:
        return incident

    incident.assigned_to = assignee
    db.add(
        IncidentEvent(
            incident_id=incident.id,
            event_type="assigned",
            payload={"from": old, "to": assignee, "actor": actor or "system"},
        )
    )
    return incident


def add_deviation_link(
    db: Session,
    incident: Incident,
    deviation_id: int,
    actor: str | None = None,
) -> None:
    """Связывает отклонение с инцидентом без commit (идемпотентно)."""
    deviation = db.scalar(
        select(EquipmentDeviation)
        .where(EquipmentDeviation.id == deviation_id)
        .with_for_update(),
    )
    if deviation is None:
        raise DeviationNotFoundError("Отклонение не найдено")
    if deviation.equipment_id != incident.equipment_id:
        raise DeviationEquipmentMismatchError(
            f"Отклонение {deviation_id} относится к другому оборудованию",
        )

    existing = db.scalar(
        select(IncidentDeviation).where(
            IncidentDeviation.deviation_id == deviation_id,
        ),
    )
    if existing is not None:
        if existing.incident_id == incident.id:
            return
        raise ValueError(
            f"Отклонение {deviation_id} уже привязано "
            f"к инциденту {existing.incident_id}",
        )

    db.add(
        IncidentDeviation(
            incident_id=incident.id,
            deviation_id=deviation_id,
        )
    )
    db.add(
        IncidentEvent(
            incident_id=incident.id,
            event_type="deviation_linked",
            payload={
                "deviation_id": deviation_id,
                "actor": actor or "system",
            },
        )
    )


def link_deviation(
    db: Session,
    incident: Incident,
    deviation_id: int,
    actor: str | None = None,
) -> None:
    """Привязывает отклонение (идемпотентно) и фиксирует транзакцию."""
    add_deviation_link(db, incident, deviation_id, actor=actor)
    db.commit()

    logger.info(
        "incident_deviation_linked",
        incident_id=incident.id,
        deviation_id=deviation_id,
    )
