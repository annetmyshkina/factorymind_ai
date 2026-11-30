from datetime import UTC

import httpx2

from app.crm.base import CRMTaskInput
from app.crm.errors import CRMDeliveryError
from app.crm.http import request_json


class AmoCRMProvider:
    name = "amocrm"

    def __init__(
        self,
        *,
        base_url: str,
        access_token: str,
        responsible_user_id: int | None = None,
        timeout: float = 10.0,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._responsible_user_id = responsible_user_id
        self._client = httpx2.Client(
            base_url=base_url.rstrip("/") + "/",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=timeout,
            transport=transport,
        )

    def create_task(self, task: CRMTaskInput) -> str:
        payload: dict[str, object] = {
            "text": f"{task.title}\n\n{task.description}",
            "complete_till": int(task.deadline.astimezone(UTC).timestamp()),
            "request_id": task.correlation_id,
        }
        if self._responsible_user_id is not None:
            payload["responsible_user_id"] = self._responsible_user_id
        data = request_json(
            self._client,
            self.name,
            "POST",
            "api/v4/tasks",
            json=[payload],
        )
        task_id = self._extract_task_id(data)
        if task_id is None:
            raise CRMDeliveryError(
                self.name,
                "amoCRM API не вернул идентификатор задачи",
                retryable=True,
            )
        return task_id

    def complete_task(self, task_id: str, *, result: str) -> None:
        request_json(
            self._client,
            self.name,
            "PATCH",
            f"api/v4/tasks/{task_id}",
            json={
                "is_completed": True,
                "result": {"text": result},
            },
        )

    @staticmethod
    def _extract_task_id(data: object) -> str | None:
        if not isinstance(data, dict):
            return None
        embedded = data.get("_embedded")
        if not isinstance(embedded, dict):
            return None
        tasks = embedded.get("tasks")
        if not isinstance(tasks, list) or not tasks:
            return None
        task = tasks[0]
        value = task.get("id") if isinstance(task, dict) else None
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return str(value)
        return None

    def close(self) -> None:
        self._client.close()
