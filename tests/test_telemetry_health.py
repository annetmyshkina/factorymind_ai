import json
from datetime import UTC, datetime, timedelta
from threading import Event

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.models import User, UserRole
from app.auth.security import create_access_token, hash_password
from app.equipment.models import Equipment
from app.telemetry import health_worker
from app.telemetry.health import build_health, detect_outages
from app.telemetry.models import TelemetryOutage
from app.telemetry.mqtt.handler import handle_message


def _enable(client: TestClient, equipment_id: int, seconds: int = 60) -> dict:
    response = client.put(
        f"/equipment/{equipment_id}/telemetry-health-policy",
        json={"enabled": True, "stale_after_seconds": seconds},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_policy_has_grace_period_and_static_list_route_works(
    client: TestClient,
    equipment: dict,
) -> None:
    configured = _enable(client, equipment["id"])

    assert configured["status"] == "never_seen"
    assert configured["stale_after_seconds"] == 60
    assert configured["monitoring_started_at"] is not None

    listed = client.get("/equipment/telemetry-health")
    assert listed.status_code == 200, listed.text
    assert listed.json()[0]["equipment_code"] == equipment["code"]


def test_policy_validation_and_missing_equipment(
    client: TestClient,
    equipment: dict,
) -> None:
    invalid = client.put(
        f"/equipment/{equipment['id']}/telemetry-health-policy",
        json={"enabled": True, "stale_after_seconds": None},
    )
    contradictory = client.put(
        f"/equipment/{equipment['id']}/telemetry-health-policy",
        json={"enabled": False, "stale_after_seconds": 60},
    )
    missing = client.put(
        "/equipment/999/telemetry-health-policy",
        json={"enabled": True, "stale_after_seconds": 60},
    )

    assert invalid.status_code == 422
    assert contradictory.status_code == 422
    assert missing.status_code == 404


def test_only_admin_can_change_policy(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    operator = User(
        username="health-operator",
        password_hash=hash_password("test-password"),
        role=UserRole.OPERATOR,
        is_active=True,
    )
    db_session.add(operator)
    db_session.commit()
    token, _ = create_access_token(operator.id)

    response = client.put(
        f"/equipment/{equipment['id']}/telemetry-health-policy",
        headers={"Authorization": f"Bearer {token}"},
        json={"enabled": True, "stale_after_seconds": 60},
    )

    assert response.status_code == 403


def test_worker_records_one_outage_and_telemetry_resolves_it(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    _enable(client, equipment["id"], seconds=10)
    now = datetime.now(UTC)
    saved_equipment = db_session.get(Equipment, equipment["id"])
    assert saved_equipment is not None
    saved_equipment.telemetry_monitoring_started_at = now - timedelta(seconds=20)
    db_session.commit()

    assert detect_outages(db_session, now=now) == 1
    assert detect_outages(db_session, now=now) == 0

    health = client.get(f"/equipment/{equipment['id']}/telemetry-health")
    assert health.status_code == 200
    assert health.json()["status"] == "stale"
    assert health.json()["active_outage_id"] is not None
    outages = client.get(f"/equipment/{equipment['id']}/telemetry-outages")
    assert outages.status_code == 200
    assert len(outages.json()) == 1
    assert outages.json()[0]["resolved_at"] is None

    telemetry = client.post(
        f"/equipment/{equipment['id']}/telemetry",
        json={"temperature_c": 51.0, "vibration_mm_s": 2.0},
    )
    assert telemetry.status_code == 201, telemetry.text
    assert telemetry.json()["received_at"] is not None

    outage = db_session.scalar(select(TelemetryOutage))
    db_session.refresh(outage)
    assert outage.resolved_at is not None
    assert outage.resolution_reason == "telemetry_received"
    assert outage.resolution_telemetry_id == telemetry.json()["id"]


def test_mqtt_telemetry_resolves_outage(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    _enable(client, equipment["id"], seconds=10)
    now = datetime.now(UTC)
    saved_equipment = db_session.get(Equipment, equipment["id"])
    assert saved_equipment is not None
    saved_equipment.telemetry_monitoring_started_at = now - timedelta(seconds=20)
    db_session.commit()
    assert detect_outages(db_session, now=now) == 1

    handle_message(
        db_session,
        json.dumps(
            {
                "event_id": "telemetry-health-recovery",
                "equipment_code": equipment["code"],
                "measured_at": "2026-11-29T12:00:00Z",
                "temperature_c": 50.0,
                "vibration_mm_s": 1.0,
            },
        ).encode(),
    )

    outage = db_session.scalar(select(TelemetryOutage))
    assert outage is not None
    assert outage.resolution_reason == "telemetry_received"
    assert outage.resolution_telemetry_id is not None

    recovered = client.get(f"/equipment/{equipment['id']}/telemetry-health")
    assert recovered.json()["status"] == "online"
    assert recovered.json()["active_outage_id"] is None


def test_disabling_policy_resolves_outage(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    _enable(client, equipment["id"], seconds=10)
    now = datetime.now(UTC)
    saved_equipment = db_session.get(Equipment, equipment["id"])
    assert saved_equipment is not None
    saved_equipment.telemetry_monitoring_started_at = now - timedelta(seconds=20)
    db_session.commit()
    assert detect_outages(db_session, now=now) == 1

    response = client.put(
        f"/equipment/{equipment['id']}/telemetry-health-policy",
        json={"enabled": False, "stale_after_seconds": None},
    )
    assert response.status_code == 200
    assert response.json()["status"] == "not_monitored"

    outage = db_session.scalar(select(TelemetryOutage))
    db_session.refresh(outage)
    assert outage.resolution_reason == "monitoring_disabled"


def test_deactivation_resolves_outage_but_keeps_policy(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    _enable(client, equipment["id"], seconds=10)
    now = datetime.now(UTC)
    saved_equipment = db_session.get(Equipment, equipment["id"])
    assert saved_equipment is not None
    saved_equipment.telemetry_monitoring_started_at = now - timedelta(seconds=20)
    db_session.commit()
    assert detect_outages(db_session, now=now) == 1

    response = client.patch(
        f"/equipment/{equipment['id']}",
        json={"is_active": False},
    )
    assert response.status_code == 200
    health = client.get(f"/equipment/{equipment['id']}/telemetry-health").json()
    assert health["status"] == "not_monitored"
    assert health["stale_after_seconds"] == 10

    outage = db_session.scalar(select(TelemetryOutage))
    db_session.refresh(outage)
    assert outage.resolution_reason == "equipment_deactivated"


def test_reconfiguration_starts_new_grace_period_and_closes_outage(
    client: TestClient,
    db_session: Session,
    equipment: dict,
) -> None:
    _enable(client, equipment["id"], seconds=10)
    now = datetime.now(UTC)
    saved_equipment = db_session.get(Equipment, equipment["id"])
    assert saved_equipment is not None
    saved_equipment.telemetry_monitoring_started_at = now - timedelta(seconds=20)
    db_session.commit()
    assert detect_outages(db_session, now=now) == 1

    response = client.put(
        f"/equipment/{equipment['id']}/telemetry-health-policy",
        json={"enabled": True, "stale_after_seconds": 120},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "never_seen"
    assert response.json()["active_outage_id"] is None
    outage = db_session.scalar(select(TelemetryOutage))
    assert outage is not None
    assert outage.resolution_reason == "policy_reconfigured"


def test_old_telemetry_gets_new_grace_period(
    db_session: Session,
) -> None:
    now = datetime(2026, 11, 29, 12, tzinfo=UTC)
    equipment = Equipment(
        code="HEALTH-GRACE",
        name="Grace",
        equipment_type="test",
        location="test",
        telemetry_stale_after_seconds=60,
        telemetry_monitoring_started_at=now,
    )
    db_session.add(equipment)
    db_session.commit()

    health = build_health(db_session, equipment, now=now + timedelta(seconds=59))
    assert health.status == "never_seen"


def test_worker_loop_stops_cleanly(monkeypatch) -> None:
    stop_event = Event()
    calls: list[bool] = []

    class SessionContext:
        def __enter__(self):
            return object()

        def __exit__(self, *args: object) -> None:
            return None

    def detect(db: object) -> int:
        del db
        calls.append(True)
        stop_event.set()
        return 0

    monkeypatch.setattr(health_worker, "SessionLocal", SessionContext)
    monkeypatch.setattr(health_worker, "detect_outages", detect)
    health_worker.run_worker(stop_event)

    assert calls == [True]
