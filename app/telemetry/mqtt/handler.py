import json

import structlog
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.equipment.models import Equipment
from app.incidents.automation import ensure_incident_for_deviation
from app.monitoring.service import evaluate_telemetry
from app.notifications.service import (
    discard_pending_notification_metrics,
    observe_committed_notifications,
)
from app.observability.metrics import (
    observe_incident_created,
    observe_mqtt_message,
)
from app.telemetry.health import record_telemetry_recovery
from app.telemetry.models import EquipmentTelemetry, ProcessedMQTTEvent
from app.telemetry.mqtt.schemas import MQTTTelemetryMessage

logger = structlog.get_logger(__name__)
MAX_MQTT_PAYLOAD_BYTES = 64 * 1024


def handle_message(
    db: Session,
    payload: bytes,
    *,
    topic_equipment_code: str | None = None,
) -> None:
    """Обрабатывает одно MQTT-сообщение."""
    if len(payload) > MAX_MQTT_PAYLOAD_BYTES:
        observe_mqtt_message("payload_too_large")
        logger.warning("mqtt_payload_too_large", payload_size=len(payload))
        return
    try:
        raw = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError):
        observe_mqtt_message("invalid_json")
        logger.warning("mqtt_invalid_json", payload=payload[:200])
        return

    try:
        message = MQTTTelemetryMessage.model_validate(raw)
    except ValidationError as exc:
        observe_mqtt_message("invalid_schema")
        logger.warning("mqtt_invalid_schema", errors=exc.errors())
        return

    if (
        topic_equipment_code is not None
        and message.equipment_code != topic_equipment_code
    ):
        observe_mqtt_message("equipment_mismatch")
        logger.warning(
            "mqtt_equipment_code_mismatch",
            topic_equipment_code=topic_equipment_code,
            payload_equipment_code=message.equipment_code,
            event_id=message.event_id,
        )
        return

    if db.get(ProcessedMQTTEvent, message.event_id) is not None:
        observe_mqtt_message("duplicate")
        logger.info("mqtt_duplicate_event", event_id=message.event_id)
        return

    equipment = db.scalar(
        select(Equipment).where(Equipment.code == message.equipment_code),
    )
    if equipment is None:
        observe_mqtt_message("unknown_equipment")
        logger.warning(
            "mqtt_unknown_equipment",
            equipment_code=message.equipment_code,
            event_id=message.event_id,
        )
        return

    telemetry = EquipmentTelemetry(
        equipment_id=equipment.id,
        measured_at=message.measured_at,
        temperature_c=message.temperature_c,
        vibration_mm_s=message.vibration_mm_s,
        ambient_temperature_c=message.ambient_temperature_c,
        suction_pressure_kpa_g=message.suction_pressure_kpa_g,
        discharge_pressure_kpa_g=message.discharge_pressure_kpa_g,
        compressor_current_a=message.compressor_current_a,
        compressor_vsd_frequency_hz=message.compressor_vsd_frequency_hz,
        coolant_flow_rate_m3_h=message.coolant_flow_rate_m3_h,
        compressor_running=message.compressor_running,
    )
    db.add(telemetry)
    db.add(ProcessedMQTTEvent(event_id=message.event_id))
    db.flush()
    record_telemetry_recovery(db, telemetry)
    for deviation in evaluate_telemetry(db, telemetry):
        ensure_incident_for_deviation(db, deviation)
    try:
        db.commit()
    except Exception:
        discard_pending_notification_metrics(db)
        db.info.pop("auto_incident_severities", None)
        raise

    observe_committed_notifications(db)
    for severity in db.info.pop("auto_incident_severities", []):
        observe_incident_created(source="automatic", severity=severity)
    observe_mqtt_message("saved")

    logger.info(
        "mqtt_telemetry_saved",
        event_id=message.event_id,
        equipment_code=message.equipment_code,
    )
