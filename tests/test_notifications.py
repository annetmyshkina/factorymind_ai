import logging
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, settings
from app.equipment.models import Equipment
from app.incidents.models import Incident, IncidentEvent
from app.incidents.service import add_incident, change_status
from app.notifications import queue, worker
from app.notifications.errors import TelegramDeliveryError
from app.notifications.models import NotificationOutbox
from app.notifications.queue import (
    NotificationInput,
    claim_next_notification,
    execute_claimed_notification,
    recover_expired_notifications,
    render_notification,
    renew_notification_lease,
)


class FakeTelegramClient:
    def __init__(
        self,
        *,
        error: TelegramDeliveryError | None = None,
    ) -> None:
        self.error = error
        self.messages: list[str] = []

    def send_message(self, text: str) -> str:
        self.messages.append(text)
        if self.error is not None:
            raise self.error
        return "telegram-42"


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, postgres_password="test", **overrides)


def _factory(db: Session):
    return sessionmaker(
        bind=db.get_bind(),
        autoflush=False,
        expire_on_commit=False,
    )


def _enable_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "telegram_notifications_enabled", True)
    monkeypatch.setattr(settings, "telegram_bot_token", SecretStr("test-token"))
    monkeypatch.setattr(settings, "telegram_chat_id", "test-chat")


def _create_equipment(db: Session, code: str = "NOTIFY-01") -> Equipment:
    equipment = Equipment(
        code=code,
        name="Notification test",
        equipment_type="test",
        location="test",
    )
    db.add(equipment)
    db.commit()
    return equipment


def _create_automatic_incident(
    db: Session,
    equipment_id: int,
    *,
    severity: str = "critical",
) -> Incident:
    incident = add_incident(
        db,
        equipment_id=equipment_id,
        title="Перегрев",
        severity=severity,
        source="automatic",
    )
    db.commit()
    return incident


def test_enabled_notifications_require_token_and_chat() -> None:
    with pytest.raises(ValidationError, match="TELEGRAM_BOT_TOKEN"):
        _settings(telegram_notifications_enabled=True)


@pytest.mark.parametrize(
    ("bot_token", "chat_id"),
    [("", "chat"), ("   ", "chat"), ("token", ""), ("token", "   ")],
)
def test_enabled_notifications_reject_blank_credentials(
    bot_token: str,
    chat_id: str,
) -> None:
    with pytest.raises(ValidationError, match="TELEGRAM_BOT_TOKEN"):
        _settings(
            telegram_notifications_enabled=True,
            telegram_bot_token=bot_token,
            telegram_chat_id=chat_id,
        )


def test_telegram_credentials_and_base_url_are_normalized() -> None:
    configured = _settings(
        telegram_notifications_enabled=True,
        telegram_bot_token="  token  ",
        telegram_chat_id="  chat  ",
        telegram_api_base_url="https://telegram.test/",
    )

    assert configured.telegram_bot_token is not None
    assert configured.telegram_bot_token.get_secret_value() == "token"
    assert configured.telegram_chat_id == "chat"
    assert configured.telegram_api_base_url == "https://telegram.test"


@pytest.mark.parametrize(
    "base_url",
    [
        "ftp://api.telegram.org",
        "https://user:password@api.telegram.org",
        "https://api.telegram.org/custom",
        "https://api.telegram.org?token=value",
        "https://api.telegram.org/#fragment",
        "https://api.telegram.org:invalid",
    ],
)
def test_telegram_base_url_rejects_unsafe_shapes(base_url: str) -> None:
    with pytest.raises(ValidationError, match="TELEGRAM_API_BASE_URL"):
        _settings(telegram_api_base_url=base_url)


def test_production_telegram_base_url_is_restricted_to_official_api() -> None:
    with pytest.raises(ValidationError, match="api.telegram.org"):
        Settings(
            _env_file=None,
            environment="production",
            postgres_password="test",
            auth_jwt_secret="x" * 32,
            auth_bootstrap_enabled=False,
            telegram_api_base_url="https://attacker.example",
        )


def test_automatic_high_incident_is_enqueued_in_same_transaction(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)

    incident = add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Вибрация",
        severity="high",
        source="automatic",
    )

    item = db_session.scalar(select(NotificationOutbox))
    assert item is not None
    assert item.status == "pending"
    assert item.event_type == "incident_created"
    assert item.incident_id == incident.id
    assert item.payload == {
        "incident_id": incident.id,
        "equipment_id": equipment.id,
        "equipment_code": equipment.code,
        "title": "Вибрация",
        "severity": "high",
        "status": "open",
    }
    event = db_session.get(IncidentEvent, item.incident_event_id)
    assert event is not None
    assert event.payload is not None
    assert event.payload["source"] == "automatic"

    db_session.rollback()
    assert db_session.scalar(select(func.count()).select_from(Incident)) == 0
    assert db_session.scalar(select(func.count()).select_from(NotificationOutbox)) == 0


def test_disabled_manual_and_medium_incidents_are_not_enqueued(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    equipment = _create_equipment(db_session)
    add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Disabled critical",
        severity="critical",
        source="automatic",
    )
    db_session.commit()

    _enable_notifications(monkeypatch)
    add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Manual critical",
        severity="critical",
        source="manual",
    )
    add_incident(
        db_session,
        equipment_id=equipment.id,
        title="Automatic medium",
        severity="medium",
        source="automatic",
    )
    db_session.commit()

    assert db_session.scalar(select(func.count()).select_from(NotificationOutbox)) == 0


def test_resolved_and_closed_transitions_are_separate_notifications(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    incident = _create_automatic_incident(db_session, equipment.id)

    change_status(db_session, incident, "in_progress")
    change_status(db_session, incident, "resolved")
    change_status(db_session, incident, "closed")
    db_session.commit()

    items = list(
        db_session.scalars(select(NotificationOutbox).order_by(NotificationOutbox.id)),
    )
    assert [item.event_type for item in items] == [
        "incident_created",
        "incident_resolved",
        "incident_closed",
    ]
    assert len({item.incident_event_id for item in items}) == 3


def test_successful_delivery_marks_item_sent(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)
    factory = _factory(db_session)
    with factory() as db:
        claim = claim_next_notification(db, "worker-a", lease_seconds=30)
    assert claim is not None
    client = FakeTelegramClient()

    assert execute_claimed_notification(
        factory,
        claim,
        client,  # type: ignore[arg-type]
        notification_settings=_settings(
            public_app_base_url="https://factory.example/ui/",
        ),
    )

    db_session.expire_all()
    item = db_session.get(NotificationOutbox, claim.item_id)
    assert item is not None
    assert item.status == "sent"
    assert item.external_message_id == "telegram-42"
    assert item.sent_at is not None
    assert item.worker_id is None
    assert "https://factory.example/ui/#incidents" in client.messages[0]


def test_retryable_error_returns_item_to_pending_with_backoff(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)
    factory = _factory(db_session)
    with factory() as db:
        claim = claim_next_notification(db, "worker-a", lease_seconds=30)
    assert claim is not None
    client = FakeTelegramClient(
        error=TelegramDeliveryError("temporary", retryable=True),
    )

    execute_claimed_notification(
        factory,
        claim,
        client,  # type: ignore[arg-type]
        notification_settings=_settings(notification_retry_base_seconds=5),
    )

    db_session.expire_all()
    item = db_session.get(NotificationOutbox, claim.item_id)
    assert item is not None
    assert item.status == "pending"
    assert item.attempt_count == 1
    assert item.next_retry_at is not None
    assert 4 <= (item.next_retry_at - datetime.now(UTC)).total_seconds() <= 5
    assert item.error == "temporary"


def test_non_retryable_error_fails_immediately(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)
    factory = _factory(db_session)
    with factory() as db:
        claim = claim_next_notification(db, "worker-a", lease_seconds=30)
    assert claim is not None

    execute_claimed_notification(
        factory,
        claim,
        FakeTelegramClient(  # type: ignore[arg-type]
            error=TelegramDeliveryError("unauthorized", retryable=False),
        ),
        notification_settings=_settings(),
    )

    db_session.expire_all()
    item = db_session.get(NotificationOutbox, claim.item_id)
    assert item is not None
    assert item.status == "failed"
    assert item.next_retry_at is None
    assert item.error == "unauthorized"


def test_expired_lease_requeues_and_rejects_old_owner(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)
    factory = _factory(db_session)
    with factory() as db:
        old_claim = claim_next_notification(db, "worker-old", lease_seconds=30)
        assert old_claim is not None
        item = db.get(NotificationOutbox, old_claim.item_id)
        assert item is not None
        item.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    with factory() as db:
        assert recover_expired_notifications(db) == 1
        item = db.get(NotificationOutbox, old_claim.item_id)
        assert item is not None
        item.next_retry_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
        new_claim = claim_next_notification(db, "worker-new", lease_seconds=30)
    assert new_claim is not None

    new_client = FakeTelegramClient()
    assert execute_claimed_notification(
        factory,
        new_claim,
        new_client,  # type: ignore[arg-type]
        notification_settings=_settings(),
    )
    assert not execute_claimed_notification(
        factory,
        old_claim,
        FakeTelegramClient(),  # type: ignore[arg-type]
        notification_settings=_settings(),
    )

    db_session.expire_all()
    item = db_session.get(NotificationOutbox, old_claim.item_id)
    assert item is not None
    assert item.status == "sent"
    assert item.external_message_id == "telegram-42"


def test_expired_lease_recovery_is_batched(
    db_session: Session,
) -> None:
    equipment = _create_equipment(db_session)
    incident = Incident(
        equipment_id=equipment.id,
        title="Batch recovery",
        severity="critical",
    )
    db_session.add(incident)
    db_session.flush()
    expired_at = datetime.now(UTC) - timedelta(seconds=1)
    for index in range(101):
        event = IncidentEvent(
            incident_id=incident.id,
            event_type="status_changed",
            payload={"index": index},
        )
        db_session.add(event)
        db_session.flush()
        db_session.add(
            NotificationOutbox(
                event_type="incident_resolved",
                incident_id=incident.id,
                incident_event_id=event.id,
                payload={"incident_id": incident.id},
                status="running",
                worker_id="expired-worker",
                lease_token=uuid4(),
                lease_expires_at=expired_at,
                attempt_count=1,
            ),
        )
    db_session.commit()

    assert recover_expired_notifications(db_session) == 100

    counts = {
        status: count
        for status, count in db_session.execute(
            select(NotificationOutbox.status, func.count()).group_by(
                NotificationOutbox.status,
            ),
        )
    }
    assert counts == {"pending": 100, "running": 1}


def test_lease_can_only_be_renewed_by_current_owner(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)
    factory = _factory(db_session)
    with factory() as db:
        claim = claim_next_notification(db, "worker-a", lease_seconds=30)
    assert claim is not None

    with factory() as db:
        item = db.get(NotificationOutbox, claim.item_id)
        assert item is not None
        original_expiry = item.lease_expires_at
        assert original_expiry is not None
        assert renew_notification_lease(db, claim, lease_seconds=60)

    with factory() as db:
        item = db.get(NotificationOutbox, claim.item_id)
        assert item is not None
        assert item.lease_expires_at is not None
        assert item.lease_expires_at > original_expiry
        item.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
        assert not renew_notification_lease(db, claim, lease_seconds=60)


def test_long_delivery_starts_lease_heartbeat(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)
    factory = _factory(db_session)
    with factory() as db:
        claim = claim_next_notification(db, "worker-a", lease_seconds=30)
    assert claim is not None
    renewed = Event()

    def track_renewal(*args, **kwargs) -> bool:
        renewed.set()
        return True

    class WaitingClient(FakeTelegramClient):
        def send_message(self, text: str) -> str:
            assert renewed.wait(timeout=2)
            return super().send_message(text)

    monkeypatch.setattr(queue, "renew_notification_lease", track_renewal)

    assert execute_claimed_notification(
        factory,
        claim,
        WaitingClient(),  # type: ignore[arg-type]
        notification_settings=_settings(
            telegram_timeout_seconds=0.1,
            notification_worker_lease_seconds=1,
        ),
    )
    assert renewed.is_set()


def test_retry_after_delays_retry_beyond_exponential_backoff(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)
    factory = _factory(db_session)
    with factory() as db:
        claim = claim_next_notification(db, "worker-a", lease_seconds=30)
    assert claim is not None

    execute_claimed_notification(
        factory,
        claim,
        FakeTelegramClient(  # type: ignore[arg-type]
            error=TelegramDeliveryError(
                "rate limited",
                retryable=True,
                retry_after_seconds=30,
            ),
        ),
        notification_settings=_settings(notification_retry_base_seconds=5),
    )

    db_session.expire_all()
    item = db_session.get(NotificationOutbox, claim.item_id)
    assert item is not None
    assert item.next_retry_at is not None
    assert 29 <= (item.next_retry_at - datetime.now(UTC)).total_seconds() <= 30


def test_render_notification_without_public_link() -> None:
    text = render_notification(
        NotificationInput(
            event_type="incident_resolved",
            payload={
                "equipment_code": "CMP-01",
                "incident_id": 17,
                "title": "Перегрев",
                "severity": "critical",
                "status": "resolved",
            },
        ),
    )

    assert "Инцидент разрешён" in text
    assert "CMP-01" in text
    assert "Карточка:" not in text


def test_worker_loop_stops_cleanly(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop_event = Event()
    recovered: list[bool] = []

    def recover(db: Session) -> int:
        recovered.append(True)
        return 0

    def process(*args, **kwargs) -> bool:
        stop_event.set()
        return False

    monkeypatch.setattr(worker, "SessionLocal", _factory(db_session))
    monkeypatch.setattr(worker, "recover_expired_notifications", recover)
    monkeypatch.setattr(worker, "process_next_notification", process)
    monkeypatch.setattr(worker, "update_queue_metrics", lambda db: None)

    worker.run_worker(
        stop_event,
        FakeTelegramClient(),  # type: ignore[arg-type]
        worker_id="notification-worker-test",
    )

    assert recovered == [True]


def test_notification_worker_suppresses_http_request_logs() -> None:
    names = ("httpx", "httpx2", "httpcore", "httpcore2")
    original_levels = {name: logging.getLogger(name).level for name in names}
    try:
        for name in names:
            logging.getLogger(name).setLevel(logging.INFO)

        worker.suppress_http_request_logs()

        assert all(logging.getLogger(name).level > logging.CRITICAL for name in names)
    finally:
        for name, level in original_levels.items():
            logging.getLogger(name).setLevel(level)


def test_queue_metrics_include_absent_statuses(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _enable_notifications(monkeypatch)
    equipment = _create_equipment(db_session)
    _create_automatic_incident(db_session, equipment.id)

    queue.update_queue_metrics(db_session)

    from prometheus_client import REGISTRY

    assert (
        REGISTRY.get_sample_value(
            "factorymind_notification_queue_items",
            {"status": "pending"},
        )
        == 1
    )
    assert (
        REGISTRY.get_sample_value(
            "factorymind_notification_queue_items",
            {"status": "sent"},
        )
        == 0
    )
