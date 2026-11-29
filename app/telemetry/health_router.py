from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import require_admin, require_authenticated
from app.core.database import get_db
from app.equipment.models import Equipment
from app.telemetry.health import build_health, configure_policy, list_health
from app.telemetry.health_schemas import (
    TelemetryHealthPolicyUpdate,
    TelemetryHealthResponse,
    TelemetryOutageResponse,
)
from app.telemetry.models import TelemetryOutage

router = APIRouter(
    prefix="/equipment",
    tags=["Telemetry health"],
    dependencies=[Depends(require_authenticated)],
)


def _get_equipment(db: Session, equipment_id: int) -> Equipment:
    equipment = db.get(Equipment, equipment_id)
    if equipment is None:
        raise HTTPException(status_code=404, detail="Оборудование не найдено")
    return equipment


@router.get("/telemetry-health", response_model=list[TelemetryHealthResponse])
def list_telemetry_health(
    db: Session = Depends(get_db),
) -> list[TelemetryHealthResponse]:
    """Возвращает состояние доставки телеметрии по всему оборудованию."""
    return list_health(db)


@router.get(
    "/{equipment_id}/telemetry-health",
    response_model=TelemetryHealthResponse,
)
def get_telemetry_health(
    equipment_id: int,
    db: Session = Depends(get_db),
) -> TelemetryHealthResponse:
    return build_health(db, _get_equipment(db, equipment_id))


@router.put(
    "/{equipment_id}/telemetry-health-policy",
    response_model=TelemetryHealthResponse,
    dependencies=[Depends(require_admin)],
)
def update_telemetry_health_policy(
    equipment_id: int,
    payload: TelemetryHealthPolicyUpdate,
    db: Session = Depends(get_db),
) -> TelemetryHealthResponse:
    equipment = _get_equipment(db, equipment_id)
    configure_policy(
        db,
        equipment,
        enabled=payload.enabled,
        stale_after_seconds=payload.stale_after_seconds,
    )
    db.commit()
    db.refresh(equipment)
    return build_health(db, equipment)


@router.get(
    "/{equipment_id}/telemetry-outages",
    response_model=list[TelemetryOutageResponse],
)
def list_telemetry_outages(
    equipment_id: int,
    db: Session = Depends(get_db),
) -> list[TelemetryOutage]:
    _get_equipment(db, equipment_id)
    return list(
        db.scalars(
            select(TelemetryOutage)
            .where(TelemetryOutage.equipment_id == equipment_id)
            .order_by(TelemetryOutage.started_at.desc(), TelemetryOutage.id.desc()),
        ),
    )
