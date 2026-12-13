"""PostgreSQL-проверка согласованного снимка operational-отчёта."""

import os
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select

from app.ai.models import LLMCall
from app.core.database import SessionLocal, engine
from app.equipment.models import Equipment
from app.evaluation import operational
from app.evaluation.operational import OperationalMetricFilters
from app.incidents.models import (
    Incident,
    IncidentAnalysis,
    IncidentResolution,
    IncidentResolutionEvent,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("POSTGRES_INTEGRATION") != "1",
    reason="Operational snapshot требует PostgreSQL",
)

EQUIPMENT_CODE = "BENCH-OPERATIONAL-SNAPSHOT-V1"
MODEL_NAME = "benchmark-operational-snapshot-v1"


def _cleanup() -> None:
    with SessionLocal() as db:
        db.execute(delete(Equipment).where(Equipment.code == EQUIPMENT_CODE))
        db.execute(delete(LLMCall).where(LLMCall.model == MODEL_NAME))
        db.commit()


def _seed() -> None:
    with SessionLocal() as db:
        equipment = Equipment(
            code=EQUIPMENT_CODE,
            name="Operational snapshot benchmark",
            equipment_type="benchmark-operational",
            location="CI",
        )
        db.add(equipment)
        db.flush()
        incident = Incident(
            equipment_id=equipment.id,
            title="Проверка согласованного снимка",
            severity="high",
        )
        db.add(incident)
        db.flush()
        call = LLMCall(
            provider="compatible",
            model=MODEL_NAME,
            prompt_version="incident-analysis-v2",
            request_messages=[{"role": "user", "content": "diagnose"}],
            parameters={"temperature": 0},
            response_text="{}",
            status="success",
            latency_ms=1,
        )
        db.add(call)
        db.flush()
        analysis = IncidentAnalysis(
            incident_id=incident.id,
            llm_call_id=call.id,
            query="snapshot",
            prompt_version="incident-analysis-v2",
            status="completed",
            result={"benchmark": True},
        )
        db.add(analysis)
        db.flush()
        resolution = IncidentResolution(
            incident_id=incident.id,
            analysis_id=analysis.id,
            checks_performed=["Проверка"],
            confirmed_cause="Причина",
            actions_taken=["Действие"],
            outcome="Результат",
            search_text="Причина Действие Результат",
            actor="benchmark",
            actor_verified=True,
        )
        db.add(resolution)
        db.flush()
        db.add(
            IncidentResolutionEvent(
                resolution_id=resolution.id,
                event_type="confirmed",
                actor="benchmark",
                actor_verified=True,
                after_snapshot={"is_active": True},
            ),
        )
        db.commit()


def test_operational_report_uses_one_repeatable_read_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert engine.dialect.name == "postgresql"
    _cleanup()
    try:
        _seed()
        original_feedback_metrics = operational._feedback_metrics
        revoked = False

        def revoke_after_snapshot_started(db, analysis_ids):
            nonlocal revoked
            if not revoked:
                with SessionLocal() as writer:
                    resolution = writer.scalar(
                        select(IncidentResolution)
                        .join(Incident)
                        .join(Equipment)
                        .where(Equipment.code == EQUIPMENT_CODE),
                    )
                    assert resolution is not None
                    resolution.is_active = False
                    resolution.revoked_at = datetime.now(UTC)
                    writer.add(
                        IncidentResolutionEvent(
                            resolution_id=resolution.id,
                            event_type="revoked",
                            actor="concurrent-writer",
                            actor_verified=True,
                            before_snapshot={"is_active": True},
                            after_snapshot={"is_active": False},
                        ),
                    )
                    writer.commit()
                revoked = True
            return original_feedback_metrics(db, analysis_ids)

        monkeypatch.setattr(
            operational, "_feedback_metrics", revoke_after_snapshot_started
        )
        with SessionLocal() as db:
            report = operational.build_incident_analysis_operational_report(
                db,
                OperationalMetricFilters(model=MODEL_NAME),
            )

        assert revoked is True
        assert report.resolutions.active_resolution_count == 1
        assert report.resolutions.currently_revoked_resolution_count == 0
        assert report.resolutions.revoked_event_count == 0
    finally:
        _cleanup()
