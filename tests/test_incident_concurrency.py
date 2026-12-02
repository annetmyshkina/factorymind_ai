import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.core.database import SessionLocal, engine
from app.equipment.models import Equipment
from app.incidents.automation import (
    ACTIVE_INCIDENT_STATUSES,
    ensure_incident_for_deviation,
)
from app.incidents.models import Incident, IncidentDeviation, IncidentEvent
from app.incidents.service import (
    InvalidTransitionError,
    add_deviation_link,
    change_status,
)
from app.monitoring.models import EquipmentDeviation

pytestmark = pytest.mark.skipif(
    os.environ.get("POSTGRES_INTEGRATION") != "1",
    reason="Тест конкурентных блокировок требует PostgreSQL",
)


def test_parallel_deviations_share_one_automatic_incident() -> None:
    assert engine.dialect.name == "postgresql"

    equipment_code = f"CONCURRENT-{uuid4().hex[:20]}"
    with SessionLocal() as db:
        equipment = Equipment(
            code=equipment_code,
            name="Concurrency test",
            equipment_type="test",
            location="test",
        )
        db.add(equipment)
        db.commit()
        equipment_id = equipment.id

    barrier = Barrier(2)

    def create_incident_from_deviation(observed_value: float) -> int:
        with SessionLocal() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            deviation = EquipmentDeviation(
                equipment_id=equipment_id,
                metric_name="temperature_c",
                observed_value=observed_value,
                threshold_value=80.0,
                message="Concurrency test",
            )
            db.add(deviation)
            db.flush()
            barrier.wait(timeout=5)

            incident = ensure_incident_for_deviation(db, deviation)
            incident_id = incident.id
            db.commit()
            return incident_id

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [
                executor.submit(create_incident_from_deviation, value)
                for value in (90.0, 91.0)
            ]
            incident_ids = [future.result(timeout=10) for future in futures]

        with SessionLocal() as db:
            active_incidents = list(
                db.scalars(
                    select(Incident).where(
                        Incident.equipment_id == equipment_id,
                        Incident.status.in_(ACTIVE_INCIDENT_STATUSES),
                    )
                )
            )
            link_count = db.scalar(
                select(func.count())
                .select_from(IncidentDeviation)
                .join(Incident)
                .where(Incident.equipment_id == equipment_id),
            )

        assert len(set(incident_ids)) == 1
        assert len(active_incidents) == 1
        assert link_count == 2
    finally:
        with SessionLocal() as db:
            equipment = db.scalar(
                select(Equipment).where(Equipment.id == equipment_id),
            )
            if equipment is not None:
                db.delete(equipment)
                db.commit()


def test_parallel_manual_transitions_use_current_locked_status() -> None:
    assert engine.dialect.name == "postgresql"
    suffix = uuid4().hex[:20]
    with SessionLocal() as db:
        equipment = Equipment(
            code=f"TRANSITION-{suffix}",
            name="Transition concurrency test",
            equipment_type="test",
            location="test",
        )
        db.add(equipment)
        db.flush()
        incident = Incident(
            equipment_id=equipment.id,
            title="Concurrent transition",
            status="in_progress",
        )
        db.add(incident)
        db.commit()
        equipment_id = equipment.id
        incident_id = incident.id

    barrier = Barrier(2)

    def transition(target: str) -> bool:
        with SessionLocal() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait(timeout=5)
            current = db.scalar(
                select(Incident).where(Incident.id == incident_id).with_for_update(),
            )
            assert current is not None
            try:
                change_status(db, current, target, actor="concurrency-test")
            except InvalidTransitionError:
                db.rollback()
                return False
            db.commit()
            return True

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = [
                future.result(timeout=10)
                for future in (
                    executor.submit(transition, "resolved"),
                    executor.submit(transition, "open"),
                )
            ]
        with SessionLocal() as db:
            current = db.get(Incident, incident_id)
            event_count = db.scalar(
                select(func.count()).where(
                    IncidentEvent.incident_id == incident_id,
                    IncidentEvent.event_type == "status_changed",
                ),
            )
        assert sorted(results) == [False, True]
        assert current is not None
        assert current.status in {"resolved", "open"}
        assert event_count == 1
    finally:
        with SessionLocal() as db:
            equipment = db.get(Equipment, equipment_id)
            if equipment is not None:
                db.delete(equipment)
                db.commit()


def test_parallel_duplicate_deviation_link_is_idempotent() -> None:
    assert engine.dialect.name == "postgresql"
    suffix = uuid4().hex[:20]
    with SessionLocal() as db:
        equipment = Equipment(
            code=f"LINK-{suffix}",
            name="Link concurrency test",
            equipment_type="test",
            location="test",
        )
        db.add(equipment)
        db.flush()
        incident = Incident(equipment_id=equipment.id, title="Link target")
        deviation = EquipmentDeviation(
            equipment_id=equipment.id,
            metric_name="temperature_c",
            observed_value=90.0,
            threshold_value=80.0,
            message="Concurrent link",
        )
        db.add_all([incident, deviation])
        db.commit()
        equipment_id = equipment.id
        incident_id = incident.id
        deviation_id = deviation.id

    barrier = Barrier(2)

    def link(actor: str) -> None:
        with SessionLocal() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            current = db.get(Incident, incident_id)
            assert current is not None
            barrier.wait(timeout=5)
            add_deviation_link(db, current, deviation_id, actor=actor)
            db.commit()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            for future in (
                executor.submit(link, "operator-a"),
                executor.submit(link, "operator-b"),
            ):
                future.result(timeout=10)
        with SessionLocal() as db:
            link_count = db.scalar(
                select(func.count()).where(
                    IncidentDeviation.deviation_id == deviation_id,
                ),
            )
            event_count = db.scalar(
                select(func.count()).where(
                    IncidentEvent.incident_id == incident_id,
                    IncidentEvent.event_type == "deviation_linked",
                ),
            )
        assert link_count == 1
        assert event_count == 1
    finally:
        with SessionLocal() as db:
            equipment = db.get(Equipment, equipment_id)
            if equipment is not None:
                db.delete(equipment)
                db.commit()
