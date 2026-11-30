import json
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest

from app.crm.amocrm import AmoCRMProvider
from app.crm.base import CRMTaskInput
from app.crm.bitrix24 import Bitrix24Provider
from app.crm.errors import CRMDeliveryError


def _task() -> CRMTaskInput:
    return CRMTaskInput(
        title="[CRITICAL] CMP-01 — Перегрев",
        description="FactoryMind incident #42",
        deadline=datetime(2026, 11, 30, 12, 30, tzinfo=UTC),
        correlation_id="factorymind-crm-sync-42",
    )


def test_bitrix24_creates_and_completes_task() -> None:
    requests: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        requests.append((request.method, request.url.path, payload))
        if request.url.path.endswith("tasks.task.add"):
            return httpx2.Response(200, json={"result": {"task": {"id": 71}}})
        return httpx2.Response(200, json={"result": True})

    provider = Bitrix24Provider(
        webhook_url="https://factory.bitrix24.ru/rest/1/secret",
        responsible_id=17,
        transport=httpx2.MockTransport(handler),
    )
    try:
        task_id = provider.create_task(_task())
        provider.complete_task(task_id, result="resolved")
    finally:
        provider.close()

    assert task_id == "71"
    assert requests[0][1].endswith("/tasks.task.add")
    assert requests[0][2]["fields"]["RESPONSIBLE_ID"] == 17
    assert requests[0][2]["fields"]["TITLE"].startswith("[CRITICAL]")
    assert requests[1][1].endswith("/tasks.task.complete")
    assert requests[1][2] == {"taskId": "71"}


def test_amocrm_creates_standalone_task_and_completes_it() -> None:
    requests: list[tuple[str, str, object, str | None]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        payload = json.loads(request.content)
        requests.append(
            (
                request.method,
                request.url.path,
                payload,
                request.headers.get("Authorization"),
            ),
        )
        if request.method == "POST":
            return httpx2.Response(
                200,
                json={"_embedded": {"tasks": [{"id": 91}]}},
            )
        return httpx2.Response(200, json={"id": 91, "is_completed": True})

    provider = AmoCRMProvider(
        base_url="https://factory.amocrm.ru",
        access_token="amo-secret",
        responsible_user_id=23,
        transport=httpx2.MockTransport(handler),
    )
    try:
        task_id = provider.create_task(_task())
        provider.complete_task(task_id, result="Инцидент решён")
    finally:
        provider.close()

    assert task_id == "91"
    create_payload = requests[0][2]
    assert isinstance(create_payload, list)
    assert create_payload[0]["responsible_user_id"] == 23
    assert create_payload[0]["request_id"] == "factorymind-crm-sync-42"
    assert "entity_id" not in create_payload[0]
    assert requests[0][3] == "Bearer amo-secret"
    assert requests[1][0:2] == ("PATCH", "/api/v4/tasks/91")


@pytest.mark.parametrize(
    ("status_code", "retryable"),
    [(400, False), (401, False), (429, True), (503, True)],
)
def test_crm_http_errors_are_classified(
    status_code: int,
    retryable: bool,
) -> None:
    provider = AmoCRMProvider(
        base_url="https://factory.amocrm.ru",
        access_token="secret-that-must-not-leak",
        transport=httpx2.MockTransport(
            lambda request: httpx2.Response(status_code, json={"error": "x"}),
        ),
    )
    try:
        with pytest.raises(CRMDeliveryError) as caught:
            provider.create_task(_task())
    finally:
        provider.close()

    assert caught.value.retryable is retryable
    assert "secret-that-must-not-leak" not in str(caught.value)


def test_invalid_success_response_is_retryable() -> None:
    provider = Bitrix24Provider(
        webhook_url="https://factory.bitrix24.ru/rest/1/secret",
        responsible_id=17,
        transport=httpx2.MockTransport(
            lambda request: httpx2.Response(200, json={"result": {}}),
        ),
    )
    try:
        with pytest.raises(CRMDeliveryError, match="идентификатор") as caught:
            provider.create_task(_task())
    finally:
        provider.close()

    assert caught.value.retryable is True


@pytest.mark.parametrize(
    ("error_code", "retryable"),
    [("ACCESS_DENIED", False), ("QUERY_LIMIT_EXCEEDED", True)],
)
def test_bitrix24_body_error_is_classified(
    error_code: str,
    retryable: bool,
) -> None:
    provider = Bitrix24Provider(
        webhook_url="https://factory.bitrix24.ru/rest/1/secret",
        responsible_id=17,
        transport=httpx2.MockTransport(
            lambda request: httpx2.Response(200, json={"error": error_code}),
        ),
    )
    try:
        with pytest.raises(CRMDeliveryError) as caught:
            provider.create_task(_task())
    finally:
        provider.close()

    assert caught.value.retryable is retryable
