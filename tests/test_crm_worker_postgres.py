import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from app.core.config import settings
from app.core.database import SessionLocal, engine
from app.crm.models import CRMTaskSync
from app.crm.queue import claim_next_crm_task, recover_expired_crm_tasks
from app.crm.service import enqueue_critical_state
from app.equipment.models import Equipment
from app.incidents.models import Incident, IncidentEvent

pytestmark = pytest.mark.skipif(
    os.environ.get("POSTGRES_INTEGRATION") != "1",
    reason="Тест CRM SKIP LOCKED и lease recovery требует PostgreSQL",
)


def _create_sync() -> tuple[int, int]:
    suffix = uuid4().hex[:20]
    with SessionLocal() as db:
        equipment = Equipment(
            code=f"CRM-PG-{suffix}",
            name="CRM PostgreSQL",
            equipment_type="test",
            location="test",
        )
        db.add(equipment)
        db.flush()
        incident = Incident(
            equipment_id=equipment.id,
            title="Critical",
            severity="critical",
        )
        db.add(incident)
        db.flush()
        event = IncidentEvent(
            incident_id=incident.id,
            event_type="created",
            payload={"severity": "critical"},
        )
        db.add(event)
        db.flush()
        item = CRMTaskSync(
            provider="bitrix24",
            incident_id=incident.id,
            trigger_event_id=event.id,
            payload={"deadline": datetime.now(UTC).isoformat()},
        )
        db.add(item)
        db.commit()
        return equipment.id, item.id


def _cleanup(equipment_id: int) -> None:
    with SessionLocal() as db:
        equipment = db.get(Equipment, equipment_id)
        if equipment is not None:
            db.delete(equipment)
            db.commit()


def test_parallel_workers_claim_crm_task_only_once() -> None:
    assert engine.dialect.name == "postgresql"
    equipment_id, item_id = _create_sync()
    barrier = Barrier(2)

    def claim(worker_id: str):
        with SessionLocal() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait(timeout=5)
            return claim_next_crm_task(
                db,
                worker_id,
                providers=("bitrix24",),
                lease_seconds=30,
            )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            claims = [
                future.result(timeout=10)
                for future in (
                    executor.submit(claim, "worker-a"),
                    executor.submit(claim, "worker-b"),
                )
            ]
        claimed = [item for item in claims if item is not None]
        assert len(claimed) == 1
        assert claimed[0].item_id == item_id
    finally:
        _cleanup(equipment_id)


def test_postgres_recovers_expired_crm_lease() -> None:
    assert engine.dialect.name == "postgresql"
    equipment_id, item_id = _create_sync()
    try:
        with SessionLocal() as db:
            claim = claim_next_crm_task(
                db,
                "worker-dead",
                providers=("bitrix24",),
                lease_seconds=30,
            )
            assert claim is not None
            item = db.get(CRMTaskSync, item_id)
            assert item is not None
            item.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
        with SessionLocal() as db:
            assert recover_expired_crm_tasks(db) == 1
        with SessionLocal() as db:
            item = db.scalar(select(CRMTaskSync).where(CRMTaskSync.id == item_id))
            assert item is not None
            assert item.status == "pending"
            assert item.worker_id is None
            assert item.lease_token is None
    finally:
        _cleanup(equipment_id)


def test_parallel_transitions_create_one_active_crm_cycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert engine.dialect.name == "postgresql"
    monkeypatch.setattr(settings, "bitrix24_enabled", True)
    monkeypatch.setattr(settings, "amocrm_enabled", False)
    suffix = uuid4().hex[:20]
    with SessionLocal() as db:
        equipment = Equipment(
            code=f"CRM-PG-TRANSITION-{suffix}",
            name="CRM transition concurrency",
            equipment_type="test",
            location="test",
        )
        db.add(equipment)
        db.flush()
        incident = Incident(
            equipment_id=equipment.id,
            title="Critical",
            severity="critical",
        )
        db.add(incident)
        db.commit()
        equipment_id = equipment.id
        incident_id = incident.id

    barrier = Barrier(2)

    def enqueue(actor: str) -> int:
        with SessionLocal() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            current = db.get(Incident, incident_id)
            assert current is not None
            event = IncidentEvent(
                incident_id=incident_id,
                event_type="severity_changed",
                payload={"actor": actor, "to": "critical"},
            )
            db.add(event)
            db.flush()
            barrier.wait(timeout=5)
            created = enqueue_critical_state(db, incident=current, event=event)
            db.commit()
            return len(created)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            created_counts = [
                future.result(timeout=10)
                for future in (
                    executor.submit(enqueue, "operator-a"),
                    executor.submit(enqueue, "operator-b"),
                )
            ]
        with SessionLocal() as db:
            rows = list(
                db.scalars(
                    select(CRMTaskSync).where(
                        CRMTaskSync.incident_id == incident_id,
                        CRMTaskSync.desired_state == "active",
                    ),
                ),
            )
        assert sorted(created_counts) == [0, 1]
        assert len(rows) == 1
    finally:
        _cleanup(equipment_id)
