from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, settings
from app.crm import worker
from app.crm.base import CRMTaskInput
from app.crm.errors import CRMDeliveryError
from app.crm.models import CRMTaskSync
from app.crm.queue import (
    claim_next_crm_task,
    execute_claimed_crm_task,
    process_next_crm_task,
    recover_expired_crm_tasks,
)
from app.equipment.models import Equipment
from app.incidents.models import IncidentEvent
from app.incidents.service import add_incident, change_severity, change_status


class FakeCRMProvider:
    def __init__(
        self,
        name: str,
        *,
        error: CRMDeliveryError | None = None,
    ) -> None:
        self.name = name
        self.error = error
        self.created: list[CRMTaskInput] = []
        self.completed: list[tuple[str, str]] = []

    def create_task(self, task: CRMTaskInput) -> str:
        self.created.append(task)
        if self.error is not None:
            raise self.error
        return f"{self.name}-{len(self.created)}"

    def complete_task(self, task_id: str, *, result: str) -> None:
        self.completed.append((task_id, result))
        if self.error is not None:
            raise self.error

    def close(self) -> None:
        return None


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, postgres_password="test", **overrides)


def _factory(db: Session):
    return sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        expire_on_commit=False,
    )


def _enable_both(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "bitrix24_enabled", True)
    monkeypatch.setattr(settings, "amocrm_enabled", True)


def _equipment(db: Session) -> Equipment:
    equipment = Equipment(
        code="CRM-COMPRESSOR-01",
        name="Компрессор CRM",
        equipment_type="screw_compressor",
        location="Компрессорная",
    )
    db.add(equipment)
    db.commit()
    return equipment


def test_critical_incident_enqueues_both_crms_in_same_transaction(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_both(monkeypatch)
    equipment = _equipment(db_session)

    incident = add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Критический перегрев",
        description="Температура выше аварийного порога",
        severity="critical",
        source="manual",
    )
    rows = list(db_session.scalars(select(CRMTaskSync).order_by(CRMTaskSync.id)))

    assert [row.provider for row in rows] == ["bitrix24", "amocrm"]
    assert all(row.incident_id == incident.id for row in rows)
    assert all(row.status == "pending" for row in rows)
    assert all(row.payload["equipment_code"] == equipment.code for row in rows)

    db_session.rollback()
    assert db_session.scalar(select(func.count()).select_from(CRMTaskSync)) == 0


def test_crm_status_api_never_exposes_credentials(
    client: TestClient,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_both(monkeypatch)
    monkeypatch.setattr(
        settings,
        "bitrix24_webhook_url",
        "https://bitrix.example/rest/1/very-secret",
    )
    monkeypatch.setattr(settings, "amocrm_access_token", "another-secret")
    created = client.post(
        "/incidents",
        json={
            "equipment_id": equipment["id"],
            "title": "Критический отказ",
            "severity": "critical",
        },
    )
    assert created.status_code == 201, created.text

    connections = client.get("/integrations/crm")
    tasks = client.get(f"/incidents/{created.json()['id']}/crm-tasks")

    assert connections.status_code == 200
    assert connections.json() == [
        {"provider": "bitrix24", "enabled": True},
        {"provider": "amocrm", "enabled": True},
    ]
    assert "secret" not in connections.text.lower()
    assert tasks.status_code == 200
    assert [item["provider"] for item in tasks.json()] == ["bitrix24", "amocrm"]
    assert all("payload" not in item for item in tasks.json())


def test_only_critical_active_incident_is_enqueued(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_both(monkeypatch)
    equipment = _equipment(db_session)
    incident = add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Предупреждение",
        severity="high",
    )
    db_session.commit()

    assert db_session.scalar(select(func.count()).select_from(CRMTaskSync)) == 0

    change_severity(db_session, incident, "critical", actor="operator")
    db_session.commit()
    rows = list(db_session.scalars(select(CRMTaskSync)))
    assert len(rows) == 2

    change_severity(db_session, incident, "high", actor="operator")
    db_session.commit()
    assert all(row.desired_state == "completed" for row in rows)
    assert all(row.status == "completed" for row in rows)
    assert all(row.external_task_id is None for row in rows)
    events = list(
        db_session.scalars(
            select(IncidentEvent).where(
                IncidentEvent.incident_id == incident.id,
                IncidentEvent.event_type == "severity_changed",
            ),
        ),
    )
    assert [event.payload["to"] for event in events if event.payload] == [
        "critical",
        "high",
    ]


def test_database_rejects_second_active_cycle_for_provider(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "bitrix24_enabled", True)
    equipment = _equipment(db_session)
    incident = add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Критический отказ",
        severity="critical",
    )
    db_session.commit()
    first = db_session.scalar(select(CRMTaskSync))
    assert first is not None
    second_event = IncidentEvent(
        incident_id=incident.id,
        event_type="severity_changed",
        payload={"from": "high", "to": "critical"},
    )
    db_session.add(second_event)
    db_session.commit()

    duplicate = CRMTaskSync(
        provider="bitrix24",
        incident_id=incident.id,
        trigger_event_id=second_event.id,
        payload={"deadline": datetime.now(UTC).isoformat()},
    )
    db_session.add(duplicate)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    first = db_session.get(CRMTaskSync, first.id)
    assert first is not None
    first.desired_state = "completed"
    db_session.add(
        CRMTaskSync(
            provider="bitrix24",
            incident_id=incident.id,
            trigger_event_id=second_event.id,
            payload={"deadline": datetime.now(UTC).isoformat()},
        ),
    )
    db_session.commit()


def test_worker_creates_and_completes_tasks_then_reopen_starts_new_cycle(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_both(monkeypatch)
    equipment = _equipment(db_session)
    incident = add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Аварийная остановка",
        severity="critical",
    )
    db_session.commit()
    factory = _factory(db_session)
    providers = {
        "bitrix24": FakeCRMProvider("bitrix24"),
        "amocrm": FakeCRMProvider("amocrm"),
    }
    crm_settings = _settings(
        bitrix24_enabled=True,
        bitrix24_webhook_url="https://bitrix.example/rest/1/token",
        bitrix24_responsible_id=1,
        amocrm_enabled=True,
        amocrm_base_url="https://amo.example",
        amocrm_access_token="token",
    )

    assert process_next_crm_task(
        factory,
        "worker-a",
        providers,  # type: ignore[arg-type]
        crm_settings=crm_settings,
    )
    assert process_next_crm_task(
        factory,
        "worker-a",
        providers,  # type: ignore[arg-type]
        crm_settings=crm_settings,
    )
    db_session.expire_all()
    rows = list(db_session.scalars(select(CRMTaskSync).order_by(CRMTaskSync.id)))
    assert all(row.status == "active" for row in rows)
    assert all(row.external_task_id for row in rows)
    assert all(provider.created for provider in providers.values())

    change_status(db_session, incident, "in_progress")
    change_status(db_session, incident, "resolved")
    db_session.commit()
    assert all(row.status == "pending" for row in rows)
    assert all(row.desired_state == "completed" for row in rows)

    for _ in providers:
        assert process_next_crm_task(
            factory,
            "worker-a",
            providers,  # type: ignore[arg-type]
            crm_settings=crm_settings,
        )
    db_session.expire_all()
    assert all(row.status == "completed" for row in rows)
    assert all(provider.completed for provider in providers.values())

    change_status(db_session, incident, "in_progress")
    db_session.commit()
    all_rows = list(
        db_session.scalars(select(CRMTaskSync).order_by(CRMTaskSync.id)),
    )
    assert len(all_rows) == 4
    assert [row.status for row in all_rows[-2:]] == ["pending", "pending"]


def test_retryable_failure_uses_backoff(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "bitrix24_enabled", True)
    equipment = _equipment(db_session)
    add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Критический отказ",
        severity="critical",
    )
    db_session.commit()
    factory = _factory(db_session)
    provider = FakeCRMProvider(
        "bitrix24",
        error=CRMDeliveryError("bitrix24", "temporary", retryable=True),
    )
    with factory() as db:
        claim = claim_next_crm_task(
            db,
            "worker-a",
            providers=("bitrix24",),
            lease_seconds=30,
        )
    assert claim is not None

    assert execute_claimed_crm_task(
        factory,
        claim,
        {"bitrix24": provider},
        crm_settings=_settings(crm_retry_base_seconds=5),
    )

    db_session.expire_all()
    row = db_session.get(CRMTaskSync, claim.item_id)
    assert row is not None
    assert row.status == "pending"
    assert row.attempt_count == 1
    assert row.next_retry_at is not None
    assert row.error == "temporary"


def test_expired_owner_cannot_publish_stale_result(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "bitrix24_enabled", True)
    equipment = _equipment(db_session)
    add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Критический отказ",
        severity="critical",
    )
    db_session.commit()
    factory = _factory(db_session)
    with factory() as db:
        old_claim = claim_next_crm_task(
            db,
            "worker-old",
            providers=("bitrix24",),
            lease_seconds=30,
        )
        assert old_claim is not None
        row = db.get(CRMTaskSync, old_claim.item_id)
        assert row is not None
        row.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    with factory() as db:
        assert recover_expired_crm_tasks(db) == 1
        new_claim = claim_next_crm_task(
            db,
            "worker-new",
            providers=("bitrix24",),
            lease_seconds=30,
        )
    assert new_claim is not None
    provider = FakeCRMProvider("bitrix24")

    assert not execute_claimed_crm_task(
        factory,
        old_claim,
        {"bitrix24": provider},
    )
    assert provider.created == []
    assert execute_claimed_crm_task(
        factory,
        new_claim,
        {"bitrix24": provider},
    )


def test_worker_loop_stops_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    stop_event = Event()
    calls: list[bool] = []

    class SessionContext:
        def __enter__(self):
            return object()

        def __exit__(self, *args: object) -> None:
            return None

    def process(*args: object, **kwargs: object) -> bool:
        calls.append(True)
        stop_event.set()
        return False

    monkeypatch.setattr(worker, "SessionLocal", SessionContext)
    monkeypatch.setattr(worker, "recover_expired_crm_tasks", lambda db: 0)
    monkeypatch.setattr(worker, "process_next_crm_task", process)
    monkeypatch.setattr(worker, "update_crm_queue_metrics", lambda db: None)
    worker.run_worker(
        stop_event,
        {"bitrix24": FakeCRMProvider("bitrix24")},  # type: ignore[dict-item]
        worker_id="crm-worker-test",
    )

    assert calls == [True]
