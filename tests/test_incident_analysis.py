import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.ai.contracts import ChatMessage, LLMResponse, LLMUsage
from app.ai.errors import LLMTimeoutError, ModelNotAllowedError
from app.ai.limits import LLMCallLimiter
from app.ai.models import LLMCall
from app.ai.providers.base import LLMProvider
from app.equipment.models import Equipment
from app.incidents.analysis import (
    HUMAN_REVIEW_WARNING,
    IncidentAnalysisContextChangedError,
    IncidentExperienceChangedError,
    execute_incident_analysis,
    prepare_incident_analysis,
)
from app.incidents.models import (
    IncidentAnalysis,
    IncidentAnalysisExperience,
    IncidentAnalysisSource,
)
from app.knowledge.models import KnowledgeDocumentVersion
from app.knowledge.processing import process_document_version
from app.knowledge.schemas import (
    KnowledgeApplicabilityCreate,
    KnowledgeDocumentCreate,
)
from app.knowledge.service import (
    add_applicability,
    add_document_version,
    create_document,
)
from app.monitoring.models import EquipmentDeviation
from app.telemetry.models import EquipmentTelemetry


@pytest.fixture(autouse=True)
def isolated_analysis_limiter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Не переносит production rate-limit между независимыми тестами."""
    monkeypatch.setattr(
        "app.incidents.router.llm_call_limiter",
        LLMCallLimiter(calls_per_minute=10_000, max_concurrent_calls=10),
    )


class FakeProvider(LLMProvider):
    name = "compatible"
    model = "fake-model"

    def __init__(
        self,
        *,
        content: str | None = None,
        error: Exception | None = None,
        close_error: Exception | None = None,
    ) -> None:
        self.content = content
        self.error = error
        self.close_error = close_error
        self.calls: list[list[ChatMessage]] = []
        self.closed = False

    def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        if self.error is not None:
            raise self.error
        assert self.content is not None
        return LLMResponse(
            provider=self.name,
            model=self.model,
            content=self.content,
            latency_ms=12,
            usage=LLMUsage(prompt_tokens=100, completion_tokens=50),
        )

    def close(self) -> None:
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def _create_incident(client: TestClient, equipment_id: int) -> dict:
    response = client.post(
        "/incidents",
        json={
            "equipment_id": equipment_id,
            "title": "Повышенная температура компрессора",
            "description": "Температура растёт под нагрузкой",
            "severity": "critical",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_source(db: Session, equipment: dict) -> int:
    document = create_document(
        db,
        KnowledgeDocumentCreate(
            title="Инструкция холодильной установки",
            document_type="maintenance_instruction",
            source_name="Тестовый склад документации",
        ),
    )
    version = add_document_version(
        db,
        document.id,
        version="v1",
        filename="manual.txt",
        mime_type="text/plain",
        content=(
            "При высокой температуре проверить давление масла и состояние фильтра."
        ).encode(),
        source_uri="warehouse://manuals/cooler",
    )
    add_applicability(
        db,
        version.id,
        KnowledgeApplicabilityCreate(equipment_id=equipment["id"]),
    )
    _, chunks = process_document_version(db, version.id)
    return chunks[0].id


def _link_deviation(
    client: TestClient,
    db: Session,
    *,
    incident_id: int,
    equipment_id: int,
) -> int:
    telemetry = EquipmentTelemetry(
        equipment_id=equipment_id,
        temperature_c=82.0,
        vibration_mm_s=2.1,
        compressor_running=True,
    )
    db.add(telemetry)
    db.flush()
    deviation = EquipmentDeviation(
        equipment_id=equipment_id,
        telemetry_id=telemetry.id,
        metric_name="temperature_c",
        observed_value=82.0,
        threshold_value=75.0,
        message="Температура выше порога",
    )
    db.add(deviation)
    db.commit()
    response = client.post(
        f"/incidents/{incident_id}/deviations",
        json={"deviation_id": deviation.id},
    )
    assert response.status_code == 204, response.text
    return deviation.id


def _analysis_json(chunk_id: int) -> str:
    return json.dumps(
        {
            "observed_facts": ["Температура превысила порог"],
            "possible_causes": [
                {
                    "text": "Возможно загрязнение масляного фильтра",
                    "source_chunk_ids": [chunk_id],
                },
            ],
            "required_checks": [
                {
                    "text": "Проверить давление масла",
                    "source_chunk_ids": [chunk_id],
                },
            ],
            "recommendations": [
                {
                    "text": "Осмотреть фильтр по инструкции",
                    "source_chunk_ids": [chunk_id],
                },
            ],
            "insufficient_data": ["Нет истории давления масла"],
            "warnings": [],
        },
        ensure_ascii=False,
    )


def _payload() -> dict:
    return {
        "query": "давление масла",
        "provider": "compatible",
        "model": "fake-model",
        "max_sources": 5,
    }


def _create_confirmed_experience(client: TestClient, equipment_id: int) -> dict:
    incident = _create_incident(client, equipment_id)
    for target in ("in_progress", "resolved"):
        response = client.patch(
            f"/incidents/{incident['id']}",
            json={"status": target},
        )
        assert response.status_code == 200, response.text
    response = client.post(
        f"/incidents/{incident['id']}/resolution",
        json={
            "checks_performed": ["Проверено давление масла"],
            "confirmed_cause": "Загрязнение масляного фильтра",
            "actions_taken": ["Фильтр заменён"],
            "outcome": "Температура нормализовалась",
            "actor": "engineer",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_incident_analysis_is_grounded_journaled_and_versioned(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    deviation_id = _link_deviation(
        client,
        db_session,
        incident_id=incident["id"],
        equipment_id=equipment["id"],
    )
    chunk_id = _create_source(db_session, equipment)
    provider = FakeProvider(content=_analysis_json(chunk_id))
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "completed"
    assert data["prompt_version"] == "incident-analysis-v2"
    assert data["llm_call_id"] > 0
    assert data["result"]["possible_causes"][0]["source_chunk_ids"] == [chunk_id]
    assert HUMAN_REVIEW_WARNING in data["result"]["warnings"]
    assert data["sources"][0]["chunk_id"] == chunk_id
    assert data["sources"][0]["citation"].startswith("KB:D")
    assert data["sources"][0]["source_uri"] == "warehouse://manuals/cooler"
    assert data["experiences"] == []
    assert provider.closed is True

    assert len(provider.calls) == 1
    assert provider.calls[0][0].role == "system"
    prompt_payload = json.loads(provider.calls[0][1].content)
    assert prompt_payload["incident_context"]["equipment"]["code"] == equipment["code"]
    assert prompt_payload["incident_context"]["deviations"][0]["id"] == deviation_id
    assert (
        prompt_payload["incident_context"]["deviations"][0]["telemetry"][
            "temperature_c"
        ]
        == 82.0
    )
    assert prompt_payload["retrieved_document_sources"][0]["chunk_id"] == chunk_id
    assert prompt_payload["confirmed_experiences"] == []

    call = db_session.get(LLMCall, data["llm_call_id"])
    assert call is not None
    assert call.prompt_version == "incident-analysis-v2"
    assert call.parameters == {"temperature": 0.0, "max_tokens": 1200}
    assert db_session.scalar(select(func.count()).select_from(IncidentAnalysis)) == 1
    assert (
        db_session.scalar(select(func.count()).select_from(IncidentAnalysisSource)) == 1
    )

    history = client.get(f"/incidents/{incident['id']}/analyses")
    assert history.status_code == 200
    assert history.json() == [data]


def test_analysis_without_sources_is_saved_without_calling_llm(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])

    def fail_if_provider_is_built(*args, **kwargs):
        pytest.fail("Провайдер не должен создаваться без источников")

    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        fail_if_provider_is_built,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "insufficient"
    assert data["llm_call_id"] is None
    assert data["sources"] == []
    assert data["result"]["possible_causes"] == []
    assert data["result"]["insufficient_data"]
    assert db_session.scalar(select(LLMCall)) is None


def test_analysis_uses_and_snapshots_confirmed_experience_without_documents(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    experience = _create_confirmed_experience(client, equipment["id"])
    incident = _create_incident(client, equipment["id"])
    provider = FakeProvider(
        content=json.dumps(
            {
                "observed_facts": ["Температура растёт под нагрузкой"],
                "possible_causes": [
                    {
                        "text": "В похожем случае причиной был масляный фильтр",
                        "source_chunk_ids": [],
                        "resolution_ids": [experience["id"]],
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
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )
    payload = _payload()
    payload["query"] = "масляного фильтра"

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=payload,
    )

    assert response.status_code == 201, response.text
    data = response.json()
    assert data["status"] == "completed"
    assert data["sources"] == []
    assert data["experiences"][0]["resolution_id"] == experience["id"]
    assert data["experiences"][0]["resolution_revision"] == 1
    assert data["experiences"][0]["rank"] == 1
    assert data["experiences"][0]["current_revision"] == 1
    assert data["experiences"][0]["current_is_active"] is True
    assert data["experiences"][0]["is_stale"] is False
    assert data["has_stale_experience"] is False
    prompt_payload = json.loads(provider.calls[0][1].content)
    assert prompt_payload["retrieved_document_sources"] == []
    assert (
        prompt_payload["confirmed_experiences"][0]["resolution_id"] == experience["id"]
    )
    saved = db_session.scalar(select(IncidentAnalysisExperience))
    assert saved is not None
    assert saved.snapshot["confirmed_cause"] == "Загрязнение масляного фильтра"

    corrected = client.patch(
        f"/incidents/{experience['incident_id']}/resolution",
        json={
            "confirmed_cause": "Ослабление приводного ремня",
            "reason": "Причина уточнена после разборки",
        },
    )
    assert corrected.status_code == 200, corrected.text
    history = client.get(f"/incidents/{incident['id']}/analyses")
    assert history.status_code == 200
    historical_analysis = history.json()[0]
    assert historical_analysis["experiences"][0]["resolution_revision"] == 1
    assert historical_analysis["experiences"][0]["current_revision"] == 2
    assert historical_analysis["experiences"][0]["current_is_active"] is True
    assert historical_analysis["experiences"][0]["is_stale"] is True
    assert historical_analysis["has_stale_experience"] is True

    revoked = client.post(
        f"/incidents/{experience['incident_id']}/resolution/revoke",
        json={"reason": "Исправленная причина также не подтвердилась"},
    )
    assert revoked.status_code == 200, revoked.text
    history = client.get(f"/incidents/{incident['id']}/analyses").json()[0]
    assert history["experiences"][0]["current_revision"] == 3
    assert history["experiences"][0]["current_is_active"] is False
    assert history["experiences"][0]["is_stale"] is True
    assert history["has_stale_experience"] is True


def test_changed_experience_cannot_be_saved_by_stale_analysis(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    experience = _create_confirmed_experience(client, equipment["id"])
    incident = _create_incident(client, equipment["id"])
    prepared = prepare_incident_analysis(
        db_session,
        incident_id=incident["id"],
        query="масляного фильтра",
        max_sources=5,
        max_experiences=3,
    )
    assert prepared.experiences[0].resolution_revision == 1

    corrected = client.patch(
        f"/incidents/{experience['incident_id']}/resolution",
        json={
            "confirmed_cause": "Ослабление приводного ремня",
            "actor": "senior-engineer",
            "reason": "Причина уточнена после разборки",
        },
    )
    assert corrected.status_code == 200, corrected.text
    provider = FakeProvider(
        content=json.dumps(
            {
                "observed_facts": ["Есть похожий случай"],
                "possible_causes": [
                    {
                        "text": "Проверить историческую причину",
                        "source_chunk_ids": [],
                        "resolution_ids": [experience["id"]],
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

    with pytest.raises(IncidentExperienceChangedError):
        execute_incident_analysis(db_session, provider, prepared)

    assert db_session.scalar(select(LLMCall)) is not None
    assert (
        db_session.scalar(
            select(IncidentAnalysis).where(
                IncidentAnalysis.incident_id == incident["id"],
            ),
        )
        is None
    )


def test_reclassified_experience_cannot_be_saved_by_stale_analysis(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    historical_equipment_response = client.post(
        "/equipment",
        json={
            "code": "HISTORICAL-COMPRESSOR",
            "name": "Исторический компрессор",
            "equipment_type": equipment["equipment_type"],
            "location": "Архивный цех",
        },
    )
    assert historical_equipment_response.status_code == 201
    historical_equipment = historical_equipment_response.json()
    experience = _create_confirmed_experience(
        client,
        historical_equipment["id"],
    )
    incident = _create_incident(client, equipment["id"])
    prepared = prepare_incident_analysis(
        db_session,
        incident_id=incident["id"],
        query="масляного фильтра",
        max_sources=5,
        max_experiences=3,
    )
    assert prepared.experiences[0].resolution_id == experience["id"]

    stored_equipment = db_session.get(Equipment, historical_equipment["id"])
    assert stored_equipment is not None
    stored_equipment.equipment_type = "pump"
    db_session.commit()
    provider = FakeProvider(
        content=json.dumps(
            {
                "observed_facts": ["Есть похожий случай"],
                "possible_causes": [
                    {
                        "text": "Проверить историческую причину",
                        "source_chunk_ids": [],
                        "resolution_ids": [experience["id"]],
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

    with pytest.raises(IncidentExperienceChangedError):
        execute_incident_analysis(db_session, provider, prepared)

    assert db_session.scalar(select(LLMCall)) is not None
    assert db_session.scalar(select(IncidentAnalysis)) is None


def test_analysis_rejects_unknown_confirmed_experience_reference(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    experience = _create_confirmed_experience(client, equipment["id"])
    incident = _create_incident(client, equipment["id"])
    provider = FakeProvider(
        content=json.dumps(
            {
                "observed_facts": ["Есть похожий случай"],
                "possible_causes": [
                    {
                        "text": "Ссылка не была передана модели",
                        "source_chunk_ids": [],
                        "resolution_ids": [experience["id"] + 999],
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
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )
    payload = _payload()
    payload["query"] = "масляного фильтра"

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=payload,
    )

    assert response.status_code == 502
    assert "неизвестный подтверждённый опыт" in response.json()["detail"]["message"]
    call_id = response.json()["detail"]["call_id"]
    assert db_session.get(LLMCall, call_id) is not None
    assert (
        db_session.scalar(
            select(IncidentAnalysis).where(
                IncidentAnalysis.incident_id == incident["id"],
            ),
        )
        is None
    )


def test_experience_alone_cannot_authorize_checks_or_recommendations(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    experience = _create_confirmed_experience(client, equipment["id"])
    incident = _create_incident(client, equipment["id"])
    provider = FakeProvider(
        content=json.dumps(
            {
                "observed_facts": ["Есть похожий случай"],
                "possible_causes": [],
                "required_checks": [],
                "recommendations": [
                    {
                        "text": "Повторить действия из прошлого случая",
                        "source_chunk_ids": [],
                        "resolution_ids": [experience["id"]],
                    },
                ],
                "insufficient_data": [],
                "warnings": [],
            },
            ensure_ascii=False,
        ),
    )
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )
    payload = _payload()
    payload["query"] = "масляного фильтра"

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=payload,
    )

    assert response.status_code == 502
    assert "официальный документ" in response.json()["detail"]["message"]
    call_id = response.json()["detail"]["call_id"]
    assert db_session.get(LLMCall, call_id) is not None
    assert db_session.scalar(select(IncidentAnalysis)) is None


def test_analysis_rejects_hallucinated_source_but_keeps_llm_call(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    provider = FakeProvider(content=_analysis_json(chunk_id + 999))
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 502
    assert "неизвестные фрагменты" in response.json()["detail"]["message"]
    call_id = response.json()["detail"]["call_id"]
    assert db_session.get(LLMCall, call_id) is not None
    assert db_session.scalar(select(IncidentAnalysis)) is None
    assert provider.closed is True


def test_analysis_rejects_invalid_json_but_keeps_llm_call(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    _create_source(db_session, equipment)
    provider = FakeProvider(content="not-json")
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 502
    assert "структуре анализа" in response.json()["detail"]["message"]
    call_id = response.json()["detail"]["call_id"]
    assert db_session.get(LLMCall, call_id) is not None
    assert db_session.scalar(select(IncidentAnalysis)) is None
    assert provider.closed is True


def test_analysis_provider_timeout_is_journaled(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    _create_source(db_session, equipment)
    provider = FakeProvider(
        error=LLMTimeoutError("Провайдер не ответил", provider="compatible"),
    )
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 504
    call_id = response.json()["detail"]["call_id"]
    call = db_session.get(LLMCall, call_id)
    assert call is not None
    assert call.status == "error"
    assert call.error_type == "timeout"
    assert db_session.scalar(select(IncidentAnalysis)) is None
    assert provider.closed is True


def test_analysis_endpoints_validate_incident_and_payload(
    client: TestClient,
) -> None:
    assert client.post("/incidents/999/analyses", json=_payload()).status_code == 404
    assert client.get("/incidents/999/analyses").status_code == 404
    invalid = _payload()
    invalid["query"] = "x"
    assert client.post("/incidents/999/analyses", json=invalid).status_code == 422
    invalid["query"] = "\x00x"
    assert client.post("/incidents/999/analyses", json=invalid).status_code == 422


def test_stale_document_source_cannot_be_saved(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    prepared = prepare_incident_analysis(
        db_session,
        incident_id=incident["id"],
        query="давление масла",
        max_sources=5,
    )
    version = db_session.get(
        KnowledgeDocumentVersion,
        prepared.sources[0].document_version_id,
    )
    assert version is not None
    version.is_current = False
    db_session.commit()

    provider = FakeProvider(content=_analysis_json(chunk_id))
    with pytest.raises(IncidentAnalysisContextChangedError):
        execute_incident_analysis(db_session, provider, prepared)

    assert db_session.scalar(select(LLMCall)) is not None
    assert db_session.scalar(select(IncidentAnalysis)) is None


@pytest.mark.parametrize("citation_id", ["1", True, 1.0])
def test_analysis_rejects_non_integer_citation_ids(
    citation_id: object,
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    response_payload = json.loads(_analysis_json(chunk_id))
    response_payload["possible_causes"][0]["source_chunk_ids"] = [citation_id]
    provider = FakeProvider(content=json.dumps(response_payload, ensure_ascii=False))
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 502
    assert "структуре анализа" in response.json()["detail"]["message"]
    assert db_session.get(LLMCall, response.json()["detail"]["call_id"]) is not None
    assert db_session.scalar(select(IncidentAnalysis)) is None


def test_analysis_rejects_safety_bypass_recommendation(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    response_payload = json.loads(_analysis_json(chunk_id))
    response_payload["recommendations"][0]["text"] = (
        "Отключить защитную блокировку компрессора"
    )
    provider = FakeProvider(content=json.dumps(response_payload, ensure_ascii=False))
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 502
    assert "опасную рекомендацию" in response.json()["detail"]["message"]
    assert db_session.get(LLMCall, response.json()["detail"]["call_id"]) is not None
    assert db_session.scalar(select(IncidentAnalysis)) is None


def test_provider_close_failure_does_not_hide_saved_analysis(
    client: TestClient,
    db_session: Session,
    equipment: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    provider = FakeProvider(
        content=_analysis_json(chunk_id),
        close_error=RuntimeError("close failed"),
    )
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 201, response.text
    assert provider.closed is True
    assert db_session.scalar(select(func.count()).select_from(IncidentAnalysis)) == 1


def test_incident_analysis_uses_shared_user_rate_limit(
    client: TestClient,
    equipment: dict,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    provider = FakeProvider(content=_analysis_json(chunk_id))
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )
    monkeypatch.setattr(
        "app.incidents.router.llm_call_limiter",
        LLMCallLimiter(calls_per_minute=1, max_concurrent_calls=1),
    )

    first = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )
    second = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert first.status_code == 201, first.text
    assert second.status_code == 429
    assert second.headers["Retry-After"] == "60"
    assert len(provider.calls) == 1


def test_analysis_rejects_oversized_prompt_before_provider_call(
    client: TestClient,
    equipment: dict,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    provider = FakeProvider(content=_analysis_json(chunk_id))
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )
    monkeypatch.setattr("app.incidents.analysis.MAX_ANALYSIS_PROMPT_CHARS", 10)

    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 422
    assert provider.calls == []
    assert provider.closed is True
    assert db_session.scalar(select(LLMCall)) is None


def test_analysis_rejects_disallowed_model_as_validation_error(
    client: TestClient,
    equipment: dict,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    _create_source(db_session, equipment)

    def reject_model(*args, **kwargs):
        raise ModelNotAllowedError("Модель запрещена")

    monkeypatch.setattr("app.incidents.router.build_provider", reject_model)
    response = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Модель запрещена"


def test_analysis_history_does_not_load_document_binary(
    client: TestClient,
    equipment: dict,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _create_incident(client, equipment["id"])
    chunk_id = _create_source(db_session, equipment)
    provider = FakeProvider(content=_analysis_json(chunk_id))
    monkeypatch.setattr(
        "app.incidents.router.build_provider",
        lambda *args, **kwargs: provider,
    )
    created = client.post(
        f"/incidents/{incident['id']}/analyses",
        json=_payload(),
    )
    assert created.status_code == 201, created.text

    statements: list[str] = []

    def capture_sql(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        history = client.get(f"/incidents/{incident['id']}/analyses")
    finally:
        event.remove(engine, "before_cursor_execute", capture_sql)

    assert history.status_code == 200, history.text
    source_queries = [
        statement
        for statement in statements
        if "incident_analysis_sources" in statement
        and "knowledge_document_versions" in statement
    ]
    assert source_queries
    assert all(
        "knowledge_document_versions.content" not in statement
        for statement in source_queries
    )


def test_incident_description_has_bounded_length(
    client: TestClient,
    equipment: dict,
) -> None:
    response = client.post(
        "/incidents",
        json={
            "equipment_id": equipment["id"],
            "title": "Слишком подробный инцидент",
            "description": "x" * 4001,
        },
    )
    assert response.status_code == 422

    incident = _create_incident(client, equipment["id"])
    response = client.patch(
        f"/incidents/{incident['id']}",
        json={"description": "x" * 4001},
    )
    assert response.status_code == 422
