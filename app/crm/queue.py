"""Lease, retry и выполнение PostgreSQL-очереди CRM-задач."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import structlog
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import Settings, settings
from app.crm.base import CRMTaskInput, CRMTaskProvider
from app.crm.errors import CRMDeliveryError
from app.crm.models import CRMTaskSync
from app.observability.metrics import (
    CRM_LEASE_RECOVERIES,
    CRM_TASK_DELIVERIES,
    set_crm_queue_counts,
)

logger = structlog.get_logger(__name__)
SessionFactory = Callable[[], Session]


@dataclass(frozen=True, slots=True)
class ClaimedCRMTask:
    item_id: int
    worker_id: str
    lease_token: UUID
    attempt: int


@dataclass(frozen=True, slots=True)
class CRMTaskAction:
    provider: str
    action: str
    task: CRMTaskInput | None
    external_task_id: str | None
    completion_result: str


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _database_now(db: Session) -> datetime:
    value = db.scalar(select(func.now()))
    if not isinstance(value, datetime):
        raise RuntimeError("База данных не вернула текущее время")
    return _utc(value)


def _clear_lease(item: CRMTaskSync) -> None:
    item.worker_id = None
    item.lease_token = None
    item.lease_expires_at = None


def claim_next_crm_task(
    db: Session,
    worker_id: str,
    *,
    providers: tuple[str, ...],
    lease_seconds: int,
) -> ClaimedCRMTask | None:
    if not providers:
        db.rollback()
        return None
    item = db.scalar(
        select(CRMTaskSync)
        .where(
            CRMTaskSync.provider.in_(providers),
            CRMTaskSync.status == "pending",
            CRMTaskSync.attempt_count < CRMTaskSync.max_attempts,
            or_(
                CRMTaskSync.next_retry_at.is_(None),
                CRMTaskSync.next_retry_at <= func.now(),
            ),
        )
        .order_by(
            func.coalesce(CRMTaskSync.next_retry_at, CRMTaskSync.created_at),
            CRMTaskSync.id,
        )
        .with_for_update(skip_locked=True)
        .limit(1),
    )
    if item is None:
        db.rollback()
        return None

    token = uuid4()
    item.status = "running"
    item.worker_id = worker_id
    item.lease_token = token
    item.lease_expires_at = _database_now(db) + timedelta(seconds=lease_seconds)
    item.attempt_count += 1
    item.next_retry_at = None
    item.error = None
    db.commit()
    return ClaimedCRMTask(item.id, worker_id, token, item.attempt_count)


def recover_expired_crm_tasks(db: Session) -> int:
    items = list(
        db.scalars(
            select(CRMTaskSync)
            .where(
                CRMTaskSync.status == "running",
                CRMTaskSync.lease_expires_at <= func.now(),
            )
            .order_by(CRMTaskSync.id)
            .with_for_update(skip_locked=True),
        ),
    )
    if not items:
        db.rollback()
        return 0
    outcomes = {"requeued": 0, "failed": 0}
    for item in items:
        _clear_lease(item)
        item.error = "Истёк lease CRM worker-а"
        if item.attempt_count >= item.max_attempts:
            outcomes["failed"] += 1
            item.status = "failed"
            item.next_retry_at = None
        else:
            outcomes["requeued"] += 1
            item.status = "pending"
            item.next_retry_at = None
    db.commit()
    for outcome, count in outcomes.items():
        if count:
            CRM_LEASE_RECOVERIES.labels(outcome=outcome).inc(count)
    logger.warning("crm_task_leases_recovered", count=len(items))
    return len(items)


def _owned_item(db: Session, claim: ClaimedCRMTask) -> CRMTaskSync | None:
    return db.scalar(
        select(CRMTaskSync)
        .where(
            CRMTaskSync.id == claim.item_id,
            CRMTaskSync.status == "running",
            CRMTaskSync.worker_id == claim.worker_id,
            CRMTaskSync.lease_token == claim.lease_token,
            CRMTaskSync.lease_expires_at > func.now(),
        )
        .with_for_update(),
    )


def _load_action(
    db: Session,
    claim: ClaimedCRMTask,
    *,
    public_app_base_url: str | None,
) -> CRMTaskAction | None:
    item = _owned_item(db, claim)
    if item is None:
        return None
    payload = item.payload
    if item.external_task_id is None:
        deadline_value = payload.get("deadline")
        if not isinstance(deadline_value, str):
            raise RuntimeError("CRM outbox не содержит deadline")
        deadline = datetime.fromisoformat(deadline_value)
        title = f"[CRITICAL] {payload['equipment_code']} — {payload['title']}"
        description_lines = [
            "FactoryMind AI: критическое состояние оборудования",
            f"Инцидент: #{payload['incident_id']}",
            f"Оборудование: {payload['equipment_code']} — {payload['equipment_name']}",
            f"Расположение: {payload['location']}",
            f"Описание: {payload.get('description') or 'не указано'}",
        ]
        if public_app_base_url:
            base_url = public_app_base_url.rstrip("/")
            description_lines.append(
                f"Карточка: {base_url}/#incidents?filter=all&incident="
                f"{payload['incident_id']}",
            )
        return CRMTaskAction(
            provider=item.provider,
            action="create",
            task=CRMTaskInput(
                title=title,
                description="\n".join(description_lines),
                deadline=deadline,
                correlation_id=f"factorymind-crm-sync-{item.id}",
            ),
            external_task_id=None,
            completion_result="",
        )
    if item.desired_state != "completed":
        raise RuntimeError("CRM sync в pending не требует внешнего действия")
    return CRMTaskAction(
        provider=item.provider,
        action="complete",
        task=None,
        external_task_id=item.external_task_id,
        completion_result=(
            f"Инцидент FactoryMind #{item.incident_id} завершён или более не critical"
        ),
    )


def _finalize_create(
    db: Session,
    claim: ClaimedCRMTask,
    external_task_id: str,
) -> bool:
    item = _owned_item(db, claim)
    if item is None:
        db.rollback()
        return False
    item.external_task_id = external_task_id
    item.attempt_count = 0
    item.next_retry_at = None
    item.error = None
    item.status = "pending" if item.desired_state == "completed" else "active"
    _clear_lease(item)
    db.commit()
    CRM_TASK_DELIVERIES.labels(
        provider=item.provider,
        action="create",
        outcome="succeeded",
    ).inc()
    return True


def _finalize_completion(db: Session, claim: ClaimedCRMTask) -> bool:
    item = _owned_item(db, claim)
    if item is None:
        db.rollback()
        return False
    item.status = "completed"
    item.completed_at = _database_now(db)
    item.next_retry_at = None
    item.error = None
    _clear_lease(item)
    db.commit()
    CRM_TASK_DELIVERIES.labels(
        provider=item.provider,
        action="complete",
        outcome="succeeded",
    ).inc()
    return True


def _finalize_failure(
    db: Session,
    claim: ClaimedCRMTask,
    *,
    message: str,
    retryable: bool,
    retry_base_seconds: int,
) -> bool:
    item = _owned_item(db, claim)
    if item is None:
        db.rollback()
        return False
    item.error = message
    _clear_lease(item)
    action = "complete" if item.external_task_id is not None else "create"
    if retryable and item.attempt_count < item.max_attempts:
        delay = retry_base_seconds * (2 ** (item.attempt_count - 1))
        item.status = "pending"
        item.next_retry_at = _database_now(db) + timedelta(seconds=delay)
        outcome = "retry_scheduled"
    else:
        item.status = "failed"
        item.next_retry_at = None
        outcome = "failed"
    db.commit()
    CRM_TASK_DELIVERIES.labels(
        provider=item.provider,
        action=action,
        outcome=outcome,
    ).inc()
    return True


def execute_claimed_crm_task(
    session_factory: SessionFactory,
    claim: ClaimedCRMTask,
    providers: Mapping[str, CRMTaskProvider],
    *,
    crm_settings: Settings = settings,
) -> bool:
    try:
        with session_factory() as db:
            action = _load_action(
                db,
                claim,
                public_app_base_url=crm_settings.public_app_base_url,
            )
        if action is None:
            return False
        provider = providers[action.provider]
        if action.action == "create":
            assert action.task is not None
            external_task_id = provider.create_task(action.task)
            with session_factory() as db:
                return _finalize_create(db, claim, external_task_id)
        assert action.external_task_id is not None
        provider.complete_task(
            action.external_task_id,
            result=action.completion_result,
        )
        with session_factory() as db:
            return _finalize_completion(db, claim)
    except CRMDeliveryError as exc:
        with session_factory() as db:
            return _finalize_failure(
                db,
                claim,
                message=str(exc),
                retryable=exc.retryable,
                retry_base_seconds=crm_settings.crm_retry_base_seconds,
            )
    except Exception:
        logger.exception(
            "crm_task_attempt_unexpected_error",
            crm_sync_id=claim.item_id,
            attempt=claim.attempt,
        )
        with session_factory() as db:
            return _finalize_failure(
                db,
                claim,
                message="Неожиданная ошибка CRM-доставки",
                retryable=True,
                retry_base_seconds=crm_settings.crm_retry_base_seconds,
            )


def process_next_crm_task(
    session_factory: SessionFactory,
    worker_id: str,
    providers: Mapping[str, CRMTaskProvider],
    *,
    crm_settings: Settings = settings,
) -> bool:
    with session_factory() as db:
        claim = claim_next_crm_task(
            db,
            worker_id,
            providers=tuple(providers),
            lease_seconds=crm_settings.crm_worker_lease_seconds,
        )
    if claim is None:
        return False
    try:
        with session_factory() as db:
            update_crm_queue_metrics(db)
    except Exception:
        logger.exception(
            "crm_queue_metrics_update_failed",
            crm_sync_id=claim.item_id,
        )
    execute_claimed_crm_task(
        session_factory,
        claim,
        providers,
        crm_settings=crm_settings,
    )
    return True


def update_crm_queue_metrics(db: Session) -> None:
    counts = {
        (provider, status): count
        for provider, status, count in db.execute(
            select(CRMTaskSync.provider, CRMTaskSync.status, func.count()).group_by(
                CRMTaskSync.provider,
                CRMTaskSync.status,
            ),
        )
    }
    set_crm_queue_counts(counts)
