import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.core.database import SessionLocal, engine
from app.equipment.models import Equipment
from app.telemetry.health import detect_outages, record_telemetry_recovery
from app.telemetry.models import EquipmentTelemetry, TelemetryOutage

pytestmark = pytest.mark.skipif(
    os.environ.get("POSTGRES_INTEGRATION") != "1",
    reason="Тест конкурентной фиксации разрывов требует PostgreSQL",
)


def test_parallel_workers_record_one_active_outage() -> None:
    assert engine.dialect.name == "postgresql"
    now = datetime.now(UTC)
    with SessionLocal() as db:
        equipment = Equipment(
            code=f"HEALTH-{uuid4().hex[:20]}",
            name="Telemetry health concurrency",
            equipment_type="test",
            location="test",
            telemetry_stale_after_seconds=10,
            telemetry_monitoring_started_at=now - timedelta(seconds=20),
        )
        db.add(equipment)
        db.commit()
        equipment_id = equipment.id

    barrier = Barrier(2)

    def scan() -> int:
        with SessionLocal() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait(timeout=5)
            return detect_outages(db, now=now)

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            created = [
                future.result(timeout=10)
                for future in (executor.submit(scan), executor.submit(scan))
            ]

        with SessionLocal() as db:
            outage_count = db.scalar(
                select(func.count())
                .select_from(TelemetryOutage)
                .where(
                    TelemetryOutage.equipment_id == equipment_id,
                    TelemetryOutage.resolved_at.is_(None),
                ),
            )

        assert sorted(created) == [0, 1]
        assert outage_count == 1
    finally:
        with SessionLocal() as db:
            equipment = db.get(Equipment, equipment_id)
            if equipment is not None:
                db.delete(equipment)
                db.commit()


def test_concurrent_detection_and_telemetry_leave_no_active_outage() -> None:
    assert engine.dialect.name == "postgresql"
    now = datetime.now(UTC)
    with SessionLocal() as db:
        equipment = Equipment(
            code=f"HEALTH-RECOVERY-{uuid4().hex[:16]}",
            name="Telemetry recovery race",
            equipment_type="test",
            location="test",
            telemetry_stale_after_seconds=10,
            telemetry_monitoring_started_at=now - timedelta(seconds=20),
        )
        db.add(equipment)
        db.commit()
        equipment_id = equipment.id

    barrier = Barrier(2)

    def scan() -> None:
        with SessionLocal() as db:
            barrier.wait(timeout=5)
            detect_outages(db, now=now)

    def receive() -> None:
        with SessionLocal() as db:
            telemetry = EquipmentTelemetry(
                equipment_id=equipment_id,
                measured_at=now,
                temperature_c=40.0,
                vibration_mm_s=1.0,
            )
            db.add(telemetry)
            db.flush()
            barrier.wait(timeout=5)
            record_telemetry_recovery(db, telemetry, now=now)
            db.commit()

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(scan), executor.submit(receive)]
            for future in futures:
                future.result(timeout=10)

        with SessionLocal() as db:
            active_count = db.scalar(
                select(func.count())
                .select_from(TelemetryOutage)
                .where(
                    TelemetryOutage.equipment_id == equipment_id,
                    TelemetryOutage.resolved_at.is_(None),
                ),
            )

        assert active_count == 0
    finally:
        with SessionLocal() as db:
            equipment = db.get(Equipment, equipment_id)
            if equipment is not None:
                db.delete(equipment)
                db.commit()
