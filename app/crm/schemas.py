from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


class CRMConnectionStatus(BaseModel):
    provider: Literal["bitrix24", "amocrm"]
    enabled: bool


class CRMTaskSyncResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    provider: Literal["bitrix24", "amocrm"]
    incident_id: int
    trigger_event_id: int
    completion_event_id: int | None
    desired_state: Literal["active", "completed"]
    status: Literal["pending", "running", "active", "completed", "failed"]
    external_task_id: str | None
    attempt_count: int
    max_attempts: int
    next_retry_at: datetime | None
    error: str | None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None
