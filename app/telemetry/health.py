"""Контроль своевременности телеметрии и журнал разрывов связи."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.equipment.models import Equipment
from app.telemetry.health_schemas import (
    TelemetryHealthResponse,
    TelemetryHealthStatus,
)
from app.telemetry.models import EquipmentTelemetry, TelemetryOutage

_ADVISORY_LOCK_NAMESPACE = 0x464D5448  # "FMTH"


def _lock_equipment(db: Session, equipment_id: int) -> None:
    """Сериализует worker и приём телеметрии для одного оборудования."""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :equipment_id)"),
        {"namespace": _ADVISORY_LOCK_NAMESPACE, "equipment_id": equipment_id},
    )


def _last_telemetry_at(db: Session, equipment_id: int) -> datetime | None:
    return db.scalar(
        select(func.max(EquipmentTelemetry.received_at)).where(
            EquipmentTelemetry.equipment_id == equipment_id,
        ),
    )


def _active_outage(db: Session, equipment_id: int) -> TelemetryOutage | None:
    return db.scalar(
        select(TelemetryOutage).where(
            TelemetryOutage.equipment_id == equipment_id,
            TelemetryOutage.resolved_at.is_(None),
        ),
    )


def _deadline(
    equipment: Equipment,
    last_telemetry_at: datetime | None,
) -> datetime | None:
    threshold = equipment.telemetry_stale_after_seconds
    started_at = equipment.telemetry_monitoring_started_at
    if threshold is None or started_at is None:
        return None
    reference = max(started_at, last_telemetry_at) if last_telemetry_at else started_at
    return reference + timedelta(seconds=threshold)


def build_health(
    db: Session,
    equipment: Equipment,
    *,
    now: datetime | None = None,
) -> TelemetryHealthResponse:
    """Вычисляет текущее состояние, не изменяя данные."""
    last_telemetry_at = _last_telemetry_at(db, equipment.id)
    outage = _active_outage(db, equipment.id)
    return _build_health_response(
        equipment,
        last_telemetry_at=last_telemetry_at,
        active_outage_id=outage.id if outage is not None else None,
        now=now or datetime.now(UTC),
    )


def _build_health_response(
    equipment: Equipment,
    *,
    last_telemetry_at: datetime | None,
    active_outage_id: int | None,
    now: datetime,
) -> TelemetryHealthResponse:
    deadline = _deadline(equipment, last_telemetry_at)

    if not equipment.is_active or deadline is None:
        health_status = TelemetryHealthStatus.NOT_MONITORED
        stale_since = None
    elif now > deadline:
        health_status = TelemetryHealthStatus.STALE
        stale_since = deadline
    elif last_telemetry_at is None:
        health_status = TelemetryHealthStatus.NEVER_SEEN
        stale_since = None
    else:
        health_status = TelemetryHealthStatus.ONLINE
        stale_since = None

    return TelemetryHealthResponse(
        equipment_id=equipment.id,
        equipment_code=equipment.code,
        status=health_status,
        stale_after_seconds=equipment.telemetry_stale_after_seconds,
        monitoring_started_at=equipment.telemetry_monitoring_started_at,
        last_telemetry_at=last_telemetry_at,
        stale_since=stale_since,
        active_outage_id=active_outage_id,
    )


def list_health(
    db: Session,
    *,
    now: datetime | None = None,
) -> list[TelemetryHealthResponse]:
    """Вычисляет состояние всего оборудования одним агрегирующим запросом."""
    latest = (
        select(
            EquipmentTelemetry.equipment_id,
            func.max(EquipmentTelemetry.received_at).label("last_telemetry_at"),
        )
        .group_by(EquipmentTelemetry.equipment_id)
        .subquery()
    )
    active_outage = (
        select(TelemetryOutage.equipment_id, TelemetryOutage.id.label("outage_id"))
        .where(TelemetryOutage.resolved_at.is_(None))
        .subquery()
    )
    rows = db.execute(
        select(
            Equipment,
            latest.c.last_telemetry_at,
            active_outage.c.outage_id,
        )
        .outerjoin(latest, latest.c.equipment_id == Equipment.id)
        .outerjoin(active_outage, active_outage.c.equipment_id == Equipment.id)
        .order_by(Equipment.id),
    ).all()
    current_time = now or datetime.now(UTC)
    return [
        _build_health_response(
            equipment,
            last_telemetry_at=last_telemetry_at,
            active_outage_id=active_outage_id,
            now=current_time,
        )
        for equipment, last_telemetry_at, active_outage_id in rows
    ]


def configure_policy(
    db: Session,
    equipment: Equipment,
    *,
    enabled: bool,
    stale_after_seconds: int | None,
    now: datetime | None = None,
) -> None:
    """Включает или выключает контроль, не выполняя commit."""
    current_time = now or datetime.now(UTC)
    _lock_equipment(db, equipment.id)
    if enabled:
        assert stale_after_seconds is not None
        _resolve_active_outage(
            db,
            equipment.id,
            resolved_at=current_time,
            reason="policy_reconfigured",
        )
        equipment.telemetry_stale_after_seconds = stale_after_seconds
        equipment.telemetry_monitoring_started_at = current_time
        return

    equipment.telemetry_stale_after_seconds = None
    equipment.telemetry_monitoring_started_at = None
    _resolve_active_outage(
        db,
        equipment.id,
        resolved_at=current_time,
        reason="monitoring_disabled",
    )


def synchronize_equipment_activity(
    db: Session,
    equipment: Equipment,
    *,
    now: datetime | None = None,
) -> None:
    """Закрывает разрыв при деактивации и даёт grace-период при возврате."""
    current_time = now or datetime.now(UTC)
    _lock_equipment(db, equipment.id)
    if equipment.is_active:
        if equipment.telemetry_stale_after_seconds is not None:
            equipment.telemetry_monitoring_started_at = current_time
        return
    _resolve_active_outage(
        db,
        equipment.id,
        resolved_at=current_time,
        reason="equipment_deactivated",
    )


def _resolve_active_outage(
    db: Session,
    equipment_id: int,
    *,
    resolved_at: datetime,
    reason: str,
    telemetry_id: int | None = None,
) -> bool:
    outage = _active_outage(db, equipment_id)
    if outage is None:
        return False
    outage.resolved_at = resolved_at
    outage.resolution_reason = reason
    outage.resolution_telemetry_id = telemetry_id
    return True


def record_telemetry_recovery(
    db: Session,
    telemetry: EquipmentTelemetry,
    *,
    now: datetime | None = None,
) -> bool:
    """Атомарно закрывает активный разрыв новым сообщением телеметрии."""
    db.flush()
    _lock_equipment(db, telemetry.equipment_id)
    return _resolve_active_outage(
        db,
        telemetry.equipment_id,
        resolved_at=now or datetime.now(UTC),
        reason="telemetry_received",
        telemetry_id=telemetry.id,
    )


def detect_outages(
    db: Session,
    *,
    now: datetime | None = None,
) -> int:
    """Создаёт отсутствующие записи о разрывах и фиксирует транзакцию."""
    current_time = now or datetime.now(UTC)
    equipment_ids = list(
        db.scalars(
            select(Equipment.id)
            .where(
                Equipment.is_active.is_(True),
                Equipment.telemetry_stale_after_seconds.is_not(None),
            )
            .order_by(Equipment.id),
        ),
    )
    created = 0
    for equipment_id in equipment_ids:
        _lock_equipment(db, equipment_id)
        equipment = db.get(Equipment, equipment_id)
        if equipment is None or not equipment.is_active:
            continue
        last_telemetry_at = _last_telemetry_at(db, equipment_id)
        deadline = _deadline(equipment, last_telemetry_at)
        if (
            deadline is None
            or current_time <= deadline
            or _active_outage(db, equipment_id) is not None
        ):
            continue
        db.add(
            TelemetryOutage(
                equipment_id=equipment_id,
                started_at=deadline,
                detected_at=current_time,
                last_telemetry_at=last_telemetry_at,
            ),
        )
        db.flush()
        created += 1
    db.commit()
    return created
