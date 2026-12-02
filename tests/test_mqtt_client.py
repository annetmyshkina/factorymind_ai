from unittest.mock import Mock

import pytest
from prometheus_client import REGISTRY

from app.telemetry.mqtt.client import MQTTSubscriber, equipment_code_from_topic


def test_subscriber_uses_configured_topic() -> None:
    subscriber = MQTTSubscriber(
        session_factory=Mock(),
        host="mqtt.test",
        port=1883,
        topic="plant/+/metrics",
        password="subscriber-secret",
    )
    client = Mock()

    subscriber._on_connect(client, None, None, 0, None)

    client.subscribe.assert_called_once_with("plant/+/metrics")
    assert subscriber._client._username == b"factorymind-api"
    assert REGISTRY.get_sample_value("factorymind_mqtt_connected") == 1


def test_subscriber_reports_disconnect() -> None:
    subscriber = MQTTSubscriber(
        session_factory=Mock(),
        host="mqtt.test",
        port=1883,
        topic="plant/+/metrics",
        password="subscriber-secret",
    )

    subscriber._on_disconnect(Mock(), None, None, 1, None)

    assert REGISTRY.get_sample_value("factorymind_mqtt_connected") == 0


def test_equipment_code_is_extracted_from_configured_topic() -> None:
    assert (
        equipment_code_from_topic(
            "site/telemetry/+/values",
            "site/telemetry/COOLER-42/values",
        )
        == "COOLER-42"
    )
    assert (
        equipment_code_from_topic(
            "site/telemetry/+/values",
            "other/telemetry/COOLER-42/values",
        )
        is None
    )


@pytest.mark.parametrize(
    "topic",
    [
        "factorymind/equipment/telemetry",
        "factorymind/+/+/telemetry",
        "factorymind/equipment/#",
    ],
)
def test_subscriber_rejects_topic_without_single_equipment_level(
    topic: str,
) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        MQTTSubscriber(
            session_factory=Mock(),
            host="mqtt.test",
            port=1883,
            topic=topic,
            password="subscriber-secret",
        )


def test_subscriber_rate_limits_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    session_factory = Mock()
    subscriber = MQTTSubscriber(
        session_factory=session_factory,
        host="mqtt.test",
        port=1883,
        topic="plant/+/metrics",
        password="subscriber-secret",
        max_messages_per_second=1,
    )
    subscriber._message_times.append(10.0)
    monkeypatch.setattr("app.telemetry.mqtt.client.time.monotonic", lambda: 10.5)

    subscriber._on_message(
        Mock(),
        None,
        Mock(topic="plant/CMP-01/metrics", payload=b"{}"),
    )

    session_factory.assert_not_called()
