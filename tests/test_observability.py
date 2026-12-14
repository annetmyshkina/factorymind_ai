import json
from pathlib import Path

from fastapi.testclient import TestClient
from prometheus_client import REGISTRY

from app.knowledge.service import MAX_KNOWLEDGE_UPLOAD_BODY_BYTES
from app.observability import router as observability_router


def _sample(name: str, labels: dict[str, str]) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0


def test_metrics_endpoint_exports_normalized_http_route(
    client: TestClient,
) -> None:
    labels = {
        "method": "GET",
        "route": "/incidents/{incident_id}",
        "status_code": "404",
    }
    before = _sample("factorymind_http_requests_total", labels)
    duration_labels = {
        "method": "GET",
        "route": "/incidents/{incident_id}",
        "status_code": "404",
    }
    duration_before = _sample(
        "factorymind_http_request_duration_seconds_count",
        duration_labels,
    )

    response = client.get("/incidents/999")
    assert response.status_code == 404

    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert metrics.headers["content-type"].startswith("text/plain")
    assert "factorymind_http_requests_total" in metrics.text
    assert _sample("factorymind_http_requests_total", labels) == before + 1
    assert (
        _sample(
            "factorymind_http_request_duration_seconds_count",
            duration_labels,
        )
        == duration_before + 1
    )
    assert 'route="/incidents/999"' not in metrics.text
    assert 'route="/metrics"' not in metrics.text


def test_http_metrics_normalize_unknown_methods(client: TestClient) -> None:
    labels = {"method": "OTHER", "route": "unmatched", "status_code": "404"}
    before = _sample("factorymind_http_requests_total", labels)

    first = client.request("FACTORYMIND-ONE", "/missing-one")
    second = client.request("FACTORYMIND-TWO", "/missing-two")

    assert first.status_code == second.status_code == 404
    assert _sample("factorymind_http_requests_total", labels) == before + 2
    metrics = client.get("/metrics").text
    assert 'method="FACTORYMIND-ONE"' not in metrics
    assert 'method="FACTORYMIND-TWO"' not in metrics


def test_rejected_upload_is_included_in_http_metrics(client: TestClient) -> None:
    labels = {"method": "POST", "route": "unmatched", "status_code": "413"}
    before = _sample("factorymind_http_requests_total", labels)

    response = client.post(
        "/knowledge/documents/1/versions",
        headers={"Content-Length": str(MAX_KNOWLEDGE_UPLOAD_BODY_BYTES + 1)},
    )

    assert response.status_code == 413
    assert response.headers["x-request-id"]
    assert _sample("factorymind_http_requests_total", labels) == before + 1


def test_metrics_endpoint_rejects_non_loopback_outside_tests(
    client: TestClient,
    monkeypatch,
) -> None:
    monkeypatch.setattr(observability_router.settings, "environment", "production")

    response = client.get("/metrics")

    assert response.status_code == 403


def test_manual_incident_is_counted_only_after_creation(
    client: TestClient,
    equipment: dict,
) -> None:
    labels = {"source": "manual", "severity": "high"}
    before = _sample("factorymind_incidents_created_total", labels)

    response = client.post(
        "/incidents",
        json={
            "equipment_id": equipment["id"],
            "title": "Проверка observability",
            "severity": "high",
        },
    )

    assert response.status_code == 201, response.text
    assert _sample("factorymind_incidents_created_total", labels) == before + 1


def test_automatic_incident_is_counted_after_telemetry_commit(
    client: TestClient,
    equipment: dict,
) -> None:
    rule = client.post(
        f"/equipment/{equipment['id']}/monitoring-rules",
        json={
            "name": "Перегрев",
            "metric_name": "temperature_c",
            "operator": "gt",
            "threshold_value": 80,
        },
    )
    assert rule.status_code == 201, rule.text
    labels = {"source": "automatic", "severity": "critical"}
    before = _sample("factorymind_incidents_created_total", labels)

    response = client.post(
        f"/equipment/{equipment['id']}/telemetry",
        json={"temperature_c": 85, "vibration_mm_s": 1},
    )

    assert response.status_code == 201, response.text
    assert _sample("factorymind_incidents_created_total", labels) == before + 1


def test_grafana_dashboard_is_valid_and_covers_core_flows() -> None:
    dashboard_path = Path(
        "deploy/grafana/dashboards/factorymind-overview.json",
    )
    dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))

    assert dashboard["uid"] == "factorymind-overview"
    panel_titles = {panel["title"] for panel in dashboard["panels"]}
    assert {
        "HTTP-запросы",
        "Обработка MQTT",
        "Созданные инциденты",
        "LLM-вызовы и latency",
        "Очередь экспериментов",
        "Очередь уведомлений",
        "Доставка Telegram",
        "CRM worker",
        "Очередь CRM",
        "Доставка CRM",
    } <= panel_titles

    expressions = {
        target["expr"]
        for panel in dashboard["panels"]
        for target in panel.get("targets", [])
    }
    assert any("factorymind_http_requests_total" in expr for expr in expressions)
    assert any("factorymind_mqtt_messages_total" in expr for expr in expressions)
    assert any("factorymind_llm_calls_total" in expr for expr in expressions)
    assert any("factorymind_experiment_queue_runs" in expr for expr in expressions)
    assert any("factorymind_notification_queue_items" in expr for expr in expressions)
    assert 'factorymind_mqtt_connected{job="factorymind-api"}' in expressions
    assert 'up{job="factorymind-worker"}' in expressions
    assert 'up{job="factorymind-notification-worker"}' in expressions
    assert 'up{job="factorymind-crm-worker"}' in expressions
    assert any("factorymind_crm_queue_items" in expr for expr in expressions)
    assert any("factorymind_crm_task_deliveries_total" in expr for expr in expressions)
