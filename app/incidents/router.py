from typing import Annotated

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.ai.errors import (
    ModelNotAllowedError,
    ProviderNotConfiguredError,
    UnknownProviderError,
)
from app.ai.limits import LLMCallLimitError
from app.ai.providers.factory import build_provider
from app.ai.runtime import llm_call_limiter
from app.auth.dependencies import (
    CurrentUser,
    require_authenticated,
    require_engineer,
    require_operator,
)
from app.core.config import settings
from app.core.database import get_db
from app.equipment.models import Equipment
from app.incidents.analysis import (
    IncidentAnalysisContextChangedError,
    IncidentAnalysisContextTooLargeError,
    IncidentExperienceChangedError,
    IncidentForAnalysisNotFoundError,
    InvalidIncidentAnalysisResponseError,
    execute_incident_analysis,
    list_incident_analyses,
    prepare_incident_analysis,
    save_insufficient_analysis,
)
from app.incidents.experience import (
    InvalidExperienceQueryError,
    SimilarIncidentNotFoundError,
    search_similar_incidents,
)
from app.incidents.feedback import revoke_resolution_on_incident_reopen
from app.incidents.models import Incident, IncidentEvent
from app.incidents.schemas import (
    IncidentAnalysisCreate,
    IncidentAnalysisResponse,
    IncidentCreate,
    IncidentDetailResponse,
    IncidentEventResponse,
    IncidentResponse,
    IncidentStatus,
    IncidentUpdate,
    LinkDeviationRequest,
    SimilarIncidentResolution,
)
from app.incidents.service import (
    DeviationNotFoundError,
    InvalidTransitionError,
    assign,
    change_severity,
    change_status,
    create_incident,
    link_deviation,
)
from app.notifications.service import (
    discard_pending_notification_metrics,
    observe_committed_notifications,
)

router = APIRouter(
    prefix="/incidents",
    tags=["Incidents"],
    dependencies=[Depends(require_authenticated)],
)

logger = structlog.get_logger(__name__)


def _load_incident(
    db: Session,
    incident_id: int,
    *,
    with_relations: bool = False,
    for_update: bool = False,
) -> Incident:
    """Загружает инцидент с equipment (и опционально deviations/events)."""
    query = (
        select(Incident)
        .where(Incident.id == incident_id)
        .options(joinedload(Incident.equipment))
    )
    if with_relations:
        query = query.options(
            selectinload(Incident.deviations),
            selectinload(Incident.events),
        )
    if for_update:
        query = query.with_for_update(of=Incident)

    incident = db.scalar(query)
    if incident is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Инцидент не найден",
        )
    return incident


@router.post(
    "",
    response_model=IncidentResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_operator)],
)
def create(
    payload: IncidentCreate,
    current_user: CurrentUser,
    db: Session = Depends(get_db),
) -> IncidentResponse:
    """Создаёт инцидент для оборудования."""
    if db.get(Equipment, payload.equipment_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Оборудование не найдено",
        )

    incident = create_incident(
        db,
        equipment_id=payload.equipment_id,
        title=payload.title,
        description=payload.description,
        severity=payload.severity,
        assigned_to=payload.assigned_to,
        actor=current_user.username,
    )
    return _load_incident(db, incident.id)


@router.get("", response_model=list[IncidentResponse])
def list_incidents(
    status_filter: Annotated[IncidentStatus | None, Query(alias="status")] = None,
    equipment_id: int | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
) -> list[IncidentResponse]:
    """Возвращает инциденты с опциональными фильтрами."""
    query = (
        select(Incident)
        .options(joinedload(Incident.equipment))
        .order_by(Incident.created_at.desc(), Incident.id.desc())
        .limit(limit)
        .offset(offset)
    )
    if status_filter is not None:
        query = query.where(Incident.status == status_filter)
    if equipment_id is not None:
        query = query.where(Incident.equipment_id == equipment_id)

    return list(db.scalars(query).all())


@router.get(
    "/{incident_id}/similar-resolutions",
    response_model=list[SimilarIncidentResolution],
)
def get_similar_resolutions(
    incident_id: int,
    q: Annotated[str, Query(min_length=2, max_length=500)],
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
    db: Session = Depends(get_db),
) -> list[SimilarIncidentResolution]:
    """Ищет активный подтверждённый опыт для того же типа оборудования."""
    try:
        return search_similar_incidents(
            db,
            incident_id=incident_id,
            query=q,
            limit=limit,
        )
    except SimilarIncidentNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Инцидент не найден",
        ) from None
    except InvalidExperienceQueryError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc


@router.get("/{incident_id}", response_model=IncidentDetailResponse)
def get_incident(
    incident_id: int,
    db: Session = Depends(get_db),
) -> IncidentDetailResponse:
    """Инцидент + отклонения + история событий."""
    incident = _load_incident(db, incident_id, with_relations=True)

    return IncidentDetailResponse(
        **IncidentResponse.model_validate(incident).model_dump(),
        deviation_ids=[d.id for d in incident.deviations],
        events=[IncidentEventResponse.model_validate(e) for e in incident.events],
    )


@router.patch(
    "/{incident_id}",
    response_model=IncidentResponse,
    dependencies=[Depends(require_operator)],
)
def update_incident(
    incident_id: int,
    payload: IncidentUpdate,
    current_user: CurrentUser,
    db: Session = Depends(get_db),
) -> IncidentResponse:
    """Обновляет статус/исполнителя/severity."""
    incident = _load_incident(db, incident_id, for_update=True)
    old_status = incident.status

    try:
        # Сначала проверяем и применяем переход статуса: при конфликте остальные
        # поля запроса ещё не успеют изменить состояние сессии.
        if payload.status is not None:
            change_status(
                db,
                incident,
                payload.status,
                actor=current_user.username,
            )
            if payload.status in {"open", "in_progress"} and old_status in {
                "resolved",
                "closed",
            }:
                revoke_resolution_on_incident_reopen(
                    db,
                    incident_id=incident.id,
                    actor=current_user.username,
                    actor_verified=True,
                )

        if payload.severity is not None:
            change_severity(
                db,
                incident,
                payload.severity,
                actor=current_user.username,
            )

        if "description" in payload.model_fields_set:
            incident.description = payload.description

        if "assigned_to" in payload.model_fields_set:
            assign(
                db,
                incident,
                payload.assigned_to,
                actor=current_user.username,
            )

        db.commit()
        observe_committed_notifications(db)

        if payload.status is not None and payload.status != old_status:
            logger.info(
                "incident_status_changed",
                incident_id=incident.id,
                from_status=old_status,
                to_status=payload.status,
                actor=current_user.username,
            )
    except InvalidTransitionError as exc:
        db.rollback()
        discard_pending_notification_metrics(db)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc
    except Exception:
        db.rollback()
        discard_pending_notification_metrics(db)
        raise

    return _load_incident(db, incident_id)


@router.post(
    "/{incident_id}/deviations",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_operator)],
)
def add_deviation(
    incident_id: int,
    payload: LinkDeviationRequest,
    current_user: CurrentUser,
    db: Session = Depends(get_db),
) -> None:
    """Привязывает отклонение к инциденту (идемпотентно)."""
    incident = _load_incident(db, incident_id)
    try:
        link_deviation(
            db,
            incident,
            payload.deviation_id,
            actor=current_user.username,
        )
    except DeviationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc


@router.post(
    "/{incident_id}/analyses",
    response_model=IncidentAnalysisResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_engineer)],
)
def create_incident_analysis(
    incident_id: int,
    payload: IncidentAnalysisCreate,
    current_user: CurrentUser,
    db: Session = Depends(get_db),
) -> IncidentAnalysisResponse:
    """Создаёт версионированный анализ с проверяемыми RAG-источниками."""
    try:
        prepared = prepare_incident_analysis(
            db,
            incident_id=incident_id,
            query=payload.query,
            max_sources=payload.max_sources,
            max_experiences=payload.max_experiences,
        )
    except IncidentForAnalysisNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Инцидент не найден",
        ) from None

    if not prepared.sources and not prepared.experiences:
        return save_insufficient_analysis(db, prepared)

    try:
        with llm_call_limiter.acquire(current_user.id):
            try:
                provider = build_provider(
                    payload.provider,
                    settings,
                    model=payload.model,
                )
            except (UnknownProviderError, ModelNotAllowedError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail=str(exc),
                ) from exc
            except ProviderNotConfiguredError as exc:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=str(exc),
                ) from exc

            try:
                call, analysis = execute_incident_analysis(db, provider, prepared)
            finally:
                try:
                    provider.close()
                except Exception:
                    logger.error(
                        "llm_provider_close_failed",
                        provider=provider.name,
                    )
    except LLMCallLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": "60"},
        ) from exc
    except IncidentAnalysisContextTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except InvalidIncidentAnalysisResponseError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"message": str(exc), "call_id": exc.call_id},
        ) from exc
    except (IncidentExperienceChangedError, IncidentAnalysisContextChangedError) as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": str(exc), "call_id": exc.call_id},
        ) from exc
    if call.status == "error":
        status_code = (
            status.HTTP_504_GATEWAY_TIMEOUT
            if call.error_type == "timeout"
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(
            status_code=status_code,
            detail={"message": call.error_message, "call_id": call.id},
        )

    assert analysis is not None
    return analysis


@router.get(
    "/{incident_id}/analyses",
    response_model=list[IncidentAnalysisResponse],
)
def get_incident_analyses(
    incident_id: int,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
) -> list[IncidentAnalysisResponse]:
    """Возвращает историю анализов без повторного вызова LLM."""
    try:
        return list_incident_analyses(
            db,
            incident_id=incident_id,
            limit=limit,
            offset=offset,
        )
    except IncidentForAnalysisNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Инцидент не найден",
        ) from None


@router.get(
    "/{incident_id}/events",
    response_model=list[IncidentEventResponse],
)
def list_events(
    incident_id: int,
    db: Session = Depends(get_db),
) -> list[IncidentEventResponse]:
    """История событий инцидента."""
    _load_incident(db, incident_id)  # 404 если нет
    events = db.scalars(
        select(IncidentEvent)
        .where(IncidentEvent.incident_id == incident_id)
        .order_by(IncidentEvent.created_at),
    ).all()
    return list(events)
