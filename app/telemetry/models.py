from datetime import UTC, datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.core.types import UTCDateTime


class EquipmentTelemetry(Base):
    __tablename__ = "equipment_telemetry"
    __table_args__ = (
        Index(
            "ix_equipment_telemetry_equipment_received",
            "equipment_id",
            "received_at",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(
        ForeignKey("equipment.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    measured_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )
    received_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )
    temperature_c: Mapped[float]
    vibration_mm_s: Mapped[float]

    ambient_temperature_c: Mapped[float | None] = mapped_column(
        nullable=True,
    )
    suction_pressure_kpa_g: Mapped[float | None] = mapped_column(
        nullable=True,
    )
    discharge_pressure_kpa_g: Mapped[float | None] = mapped_column(
        nullable=True,
    )
    compressor_current_a: Mapped[float | None] = mapped_column(
        nullable=True,
    )
    compressor_vsd_frequency_hz: Mapped[float | None] = mapped_column(
        nullable=True,
    )
    coolant_flow_rate_m3_h: Mapped[float | None] = mapped_column(
        nullable=True,
    )
    compressor_running: Mapped[bool | None] = mapped_column(
        nullable=True,
    )


class ProcessedMQTTEvent(Base):
    """Обработанное MQTT-сообщение (идемпотентность)."""

    __tablename__ = "processed_mqtt_events"

    event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )


class TelemetryOutage(Base):
    """Период, в котором оборудование не передавало телеметрию вовремя."""

    __tablename__ = "telemetry_outages"
    __table_args__ = (
        CheckConstraint(
            "resolution_reason IS NULL OR resolution_reason IN "
            "('telemetry_received', 'monitoring_disabled', "
            "'equipment_deactivated', 'policy_reconfigured')",
            name="ck_telemetry_outages_resolution_reason",
        ),
        CheckConstraint(
            "(resolved_at IS NULL AND resolution_reason IS NULL "
            "AND resolution_telemetry_id IS NULL) OR "
            "(resolved_at IS NOT NULL AND resolution_reason IS NOT NULL)",
            name="ck_telemetry_outages_resolution_state",
        ),
        Index(
            "uq_telemetry_outages_active_equipment",
            "equipment_id",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
            sqlite_where=text("resolved_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    equipment_id: Mapped[int] = mapped_column(
        ForeignKey("equipment.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    started_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    detected_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
        nullable=False,
    )
    last_telemetry_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime(),
        nullable=True,
    )
    resolution_reason: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
    )
    resolution_telemetry_id: Mapped[int | None] = mapped_column(
        ForeignKey("equipment_telemetry.id", ondelete="SET NULL"),
        nullable=True,
    )
