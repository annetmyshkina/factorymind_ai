from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class TelemetryHealthStatus(StrEnum):
    NOT_MONITORED = "not_monitored"
    NEVER_SEEN = "never_seen"
    ONLINE = "online"
    STALE = "stale"


class TelemetryHealthPolicyUpdate(BaseModel):
    """Настройка допустимого интервала между сообщениями оборудования."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    stale_after_seconds: int | None = Field(default=None, ge=10, le=2_592_000)

    @model_validator(mode="after")
    def validate_threshold(self) -> "TelemetryHealthPolicyUpdate":
        if self.enabled and self.stale_after_seconds is None:
            raise ValueError(
                "Для включения контроля укажите stale_after_seconds",
            )
        if not self.enabled and self.stale_after_seconds is not None:
            raise ValueError(
                "При отключении контроля stale_after_seconds должен быть null",
            )
        return self


class TelemetryHealthResponse(BaseModel):
    equipment_id: int
    equipment_code: str
    status: TelemetryHealthStatus
    stale_after_seconds: int | None
    monitoring_started_at: datetime | None
    last_telemetry_at: datetime | None
    stale_since: datetime | None
    active_outage_id: int | None


class TelemetryOutageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    equipment_id: int
    started_at: datetime
    detected_at: datetime
    last_telemetry_at: datetime | None
    resolved_at: datetime | None
    resolution_reason: str | None
    resolution_telemetry_id: int | None
