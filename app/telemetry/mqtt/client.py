import time
from collections import deque

import paho.mqtt.client as mqtt
import structlog
from sqlalchemy.orm import sessionmaker

from app.notifications.service import discard_pending_notification_metrics
from app.observability.metrics import MQTT_CONNECTED, observe_mqtt_message
from app.telemetry.mqtt.handler import handle_message

logger = structlog.get_logger(__name__)

MQTT_SUBSCRIBER_USERNAME = "factorymind-api"


def equipment_code_from_topic(topic_filter: str, topic: str) -> str | None:
    """Извлекает код оборудования из единственного `+` MQTT-фильтра."""
    filter_levels = topic_filter.split("/")
    topic_levels = topic.split("/")
    if len(filter_levels) != len(topic_levels):
        return None

    equipment_code: str | None = None
    for filter_level, topic_level in zip(filter_levels, topic_levels, strict=True):
        if filter_level == "+":
            if equipment_code is not None or not topic_level:
                return None
            equipment_code = topic_level
        elif filter_level == "#" or filter_level != topic_level:
            return None

    return equipment_code


class MQTTSubscriber:
    """Подписчик MQTT, запускаемый в фоновом потоке."""

    def __init__(
        self,
        session_factory: sessionmaker,
        host: str,
        port: int,
        topic: str,
        password: str,
        max_messages_per_second: int = 100,
    ) -> None:
        if topic.split("/").count("+") != 1 or "#" in topic.split("/"):
            raise ValueError("MQTT telemetry topic must contain exactly one '+' level")
        if not password:
            raise ValueError("MQTT subscriber password must not be empty")
        if max_messages_per_second <= 0:
            raise ValueError("MQTT message rate limit must be positive")

        self._session_factory = session_factory
        self._host = host
        self._port = port
        self._topic = topic
        self._max_messages_per_second = max_messages_per_second
        self._message_times: deque[float] = deque()
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        self._client.username_pw_set(MQTT_SUBSCRIBER_USERNAME, password)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    def start(self) -> None:
        self._client.connect(self._host, self._port)
        self._client.loop_start()
        logger.info("mqtt_subscriber_started", host=self._host, port=self._port)

    def stop(self) -> None:
        self._client.loop_stop()
        self._client.disconnect()
        MQTT_CONNECTED.set(0)
        logger.info("mqtt_subscriber_stopped")

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            MQTT_CONNECTED.set(1)
            client.subscribe(self._topic)
            logger.info("mqtt_subscribed", topic=self._topic)
        else:
            MQTT_CONNECTED.set(0)
            logger.error("mqtt_connect_failed", reason_code=reason_code)

    def _on_disconnect(
        self,
        client,
        userdata,
        disconnect_flags,
        reason_code,
        properties,
    ) -> None:
        del client, userdata, disconnect_flags, properties
        MQTT_CONNECTED.set(0)
        logger.warning("mqtt_disconnected", reason_code=reason_code)

    def _on_message(self, client, userdata, msg):
        now = time.monotonic()
        while self._message_times and self._message_times[0] <= now - 1:
            self._message_times.popleft()
        if len(self._message_times) >= self._max_messages_per_second:
            observe_mqtt_message("rate_limited")
            logger.warning("mqtt_rate_limit_exceeded", topic=msg.topic)
            return
        self._message_times.append(now)

        equipment_code = equipment_code_from_topic(self._topic, msg.topic)
        if equipment_code is None:
            observe_mqtt_message("unexpected_topic")
            logger.warning(
                "mqtt_unexpected_topic",
                topic=msg.topic,
                topic_filter=self._topic,
            )
            return

        with self._session_factory() as db:
            try:
                handle_message(
                    db,
                    msg.payload,
                    topic_equipment_code=equipment_code,
                )
            except Exception:
                db.rollback()
                discard_pending_notification_metrics(db)
                db.info.pop("auto_incident_severities", None)
                observe_mqtt_message("handler_error")
                logger.exception("mqtt_handler_error", topic=msg.topic)
