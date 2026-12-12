import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import delete, select, text

from app.ai.contracts import ChatMessage, LLMResponse
from app.ai.models import LLMCall
from app.ai.providers.base import LLMProvider
from app.core.database import SessionLocal, engine
from app.equipment.models import Equipment
from app.incidents.analysis import (
    IncidentExperienceChangedError,
    execute_incident_analysis,
    prepare_incident_analysis,
)
from app.incidents.experience import search_similar_incidents
from app.incidents.feedback import confirm_incident_resolution
from app.incidents.models import Incident, IncidentAnalysis
from app.incidents.schemas import IncidentResolutionCreate
from app.incidents.service import change_status, create_incident

pytestmark = pytest.mark.skipif(
    os.environ.get("POSTGRES_INTEGRATION") != "1",
    reason="FTS подтверждённого опыта требует PostgreSQL",
)


class _ExperienceProvider(LLMProvider):
    name = "compatible"
    model = "postgres-experience-test"

    def __init__(self, content: str) -> None:
        self.content = content

    def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        return LLMResponse(
            provider=self.name,
            model=self.model,
            content=self.content,
            latency_ms=1,
        )

    def close(self) -> None:
        pass


def test_postgresql_searches_only_active_confirmed_experience() -> None:
    assert engine.dialect.name == "postgresql"
    suffix = uuid4().hex[:12]
    with SessionLocal() as db:
        equipment = Equipment(
            code=f"EXPERIENCE-{suffix}",
            name="Experience retrieval equipment",
            equipment_type=f"compressor-{suffix}",
            location="Integration test",
        )
        db.add(equipment)
        db.commit()
        db.refresh(equipment)
        equipment_id = equipment.id

        historical = create_incident(
            db,
            equipment_id=equipment.id,
            title="Historical overheating",
            severity="high",
        )
        change_status(db, historical, "in_progress")
        change_status(db, historical, "resolved")
        db.commit()
        resolution = confirm_incident_resolution(
            db,
            incident_id=historical.id,
            payload=IncidentResolutionCreate(
                checks_performed=["Проверено давление масла"],
                confirmed_cause="Загрязнение масляного фильтра",
                actions_taken=["Фильтр заменён"],
                outcome="Температура нормализовалась",
                actor="postgres-test",
            ),
            actor="postgres-test",
            actor_verified=True,
        )
        target = create_incident(
            db,
            equipment_id=equipment.id,
            title="Current overheating",
            severity="high",
        )
        target_id = target.id
        historical_id = historical.id

        results = search_similar_incidents(
            db,
            incident_id=target.id,
            query="масляного фильтра",
        )
        index_exists = db.scalar(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_indexes "
                "WHERE indexname = 'ix_incident_resolutions_search')",
            ),
        )

    try:
        assert index_exists is True
        assert len(results) == 1
        assert results[0].resolution_id == resolution.id
        assert results[0].match_scope == "same_equipment"
        assert results[0].score > 0
    finally:
        with SessionLocal() as db:
            db.execute(
                delete(Incident).where(Incident.id.in_([target_id, historical_id])),
            )
            db.execute(delete(Equipment).where(Equipment.id == equipment_id))
            db.commit()


def test_postgresql_rejects_reclassified_experience_before_analysis_save() -> None:
    assert engine.dialect.name == "postgresql"
    suffix = uuid4().hex[:12]
    call_id: int | None = None
    with SessionLocal() as db:
        target_equipment = Equipment(
            code=f"EXPERIENCE-TARGET-{suffix}",
            name="Experience target",
            equipment_type=f"compressor-{suffix}",
            location="Integration test",
        )
        historical_equipment = Equipment(
            code=f"EXPERIENCE-HISTORY-{suffix}",
            name="Experience history",
            equipment_type=f"compressor-{suffix}",
            location="Integration test",
        )
        db.add_all([target_equipment, historical_equipment])
        db.commit()
        equipment_ids = [target_equipment.id, historical_equipment.id]

        historical = create_incident(
            db,
            equipment_id=historical_equipment.id,
            title="Historical oil pressure",
            severity="high",
        )
        change_status(db, historical, "in_progress")
        change_status(db, historical, "resolved")
        db.commit()
        resolution = confirm_incident_resolution(
            db,
            incident_id=historical.id,
            payload=IncidentResolutionCreate(
                checks_performed=["Проверено давление масла"],
                confirmed_cause="Загрязнение масляного фильтра",
                actions_taken=["Фильтр заменён"],
                outcome="Температура нормализовалась",
            ),
            actor="postgres-test",
            actor_verified=True,
        )
        target = create_incident(
            db,
            equipment_id=target_equipment.id,
            title="Current oil pressure",
            severity="high",
        )
        incident_ids = [historical.id, target.id]
        prepared = prepare_incident_analysis(
            db,
            incident_id=target.id,
            query="масляного фильтра",
            max_sources=5,
            max_experiences=3,
        )
        assert prepared.experiences[0].resolution_id == resolution.id

        current_historical_equipment = db.get(Equipment, historical_equipment.id)
        assert current_historical_equipment is not None
        current_historical_equipment.equipment_type = f"pump-{suffix}"
        db.commit()
        provider = _ExperienceProvider(
            json.dumps(
                {
                    "observed_facts": ["Есть похожий случай"],
                    "possible_causes": [
                        {
                            "text": "Возможна историческая причина",
                            "source_chunk_ids": [],
                            "resolution_ids": [resolution.id],
                        },
                    ],
                    "required_checks": [],
                    "recommendations": [],
                    "insufficient_data": [],
                    "warnings": [],
                },
                ensure_ascii=False,
            ),
        )
        with pytest.raises(IncidentExperienceChangedError) as error:
            execute_incident_analysis(db, provider, prepared)
        call_id = error.value.call_id
        assert (
            db.scalar(
                select(IncidentAnalysis).where(
                    IncidentAnalysis.incident_id == target.id,
                ),
            )
            is None
        )

    try:
        assert call_id is not None
    finally:
        with SessionLocal() as db:
            db.execute(delete(Incident).where(Incident.id.in_(incident_ids)))
            if call_id is not None:
                db.execute(delete(LLMCall).where(LLMCall.id == call_id))
            db.execute(delete(Equipment).where(Equipment.id.in_(equipment_ids)))
            db.commit()
