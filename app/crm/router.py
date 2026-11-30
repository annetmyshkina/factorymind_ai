from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import require_admin, require_authenticated
from app.core.config import settings
from app.core.database import get_db
from app.crm.models import CRMTaskSync
from app.crm.schemas import CRMConnectionStatus, CRMTaskSyncResponse
from app.incidents.models import Incident

connections_router = APIRouter(
    prefix="/integrations/crm",
    tags=["CRM integrations"],
    dependencies=[Depends(require_admin)],
)

tasks_router = APIRouter(
    prefix="/incidents",
    tags=["CRM integrations"],
    dependencies=[Depends(require_authenticated)],
)


@connections_router.get("", response_model=list[CRMConnectionStatus])
def list_crm_connections() -> list[CRMConnectionStatus]:
    """Показывает включённые подключения, никогда не возвращая секреты."""
    return [
        CRMConnectionStatus(
            provider="bitrix24",
            enabled=settings.bitrix24_enabled,
        ),
        CRMConnectionStatus(
            provider="amocrm",
            enabled=settings.amocrm_enabled,
        ),
    ]


@tasks_router.get(
    "/{incident_id}/crm-tasks",
    response_model=list[CRMTaskSyncResponse],
)
def list_incident_crm_tasks(
    incident_id: int,
    db: Session = Depends(get_db),
) -> list[CRMTaskSync]:
    if db.get(Incident, incident_id) is None:
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    return list(
        db.scalars(
            select(CRMTaskSync)
            .where(CRMTaskSync.incident_id == incident_id)
            .order_by(CRMTaskSync.created_at, CRMTaskSync.id),
        ),
    )
