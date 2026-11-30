from datetime import UTC

import httpx2

from app.crm.base import CRMTaskInput
from app.crm.errors import CRMDeliveryError
from app.crm.http import request_json


class Bitrix24Provider:
    name = "bitrix24"

    def __init__(
        self,
        *,
        webhook_url: str,
        responsible_id: int,
        timeout: float = 10.0,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._responsible_id = responsible_id
        self._client = httpx2.Client(
            base_url=webhook_url.rstrip("/") + "/",
            timeout=timeout,
            transport=transport,
        )

    def create_task(self, task: CRMTaskInput) -> str:
        data = request_json(
            self._client,
            self.name,
            "POST",
            "tasks.task.add",
            json={
                "fields": {
                    "TITLE": task.title,
                    "DESCRIPTION": task.description,
                    "DEADLINE": task.deadline.astimezone(UTC).isoformat(),
                    "RESPONSIBLE_ID": self._responsible_id,
                },
            },
        )
        self._raise_api_error(data)
        task_id = self._extract_task_id(data)
        if task_id is None:
            raise CRMDeliveryError(
                self.name,
                "Bitrix24 API не вернул идентификатор задачи",
                retryable=True,
            )
        return task_id

    def complete_task(self, task_id: str, *, result: str) -> None:
        del result
        data = request_json(
            self._client,
            self.name,
            "POST",
            "tasks.task.complete",
            json={"taskId": task_id},
        )
        self._raise_api_error(data)

    def _raise_api_error(self, data: object) -> None:
        if not isinstance(data, dict) or not data.get("error"):
            return
        error_code = str(data["error"])
        retryable = error_code in {
            "QUERY_LIMIT_EXCEEDED",
            "OPERATION_TIME_LIMIT",
            "INTERNAL_SERVER_ERROR",
            "ERROR_UNEXPECTED_ANSWER",
        }
        raise CRMDeliveryError(
            self.name,
            "Bitrix24 API отклонил операцию",
            retryable=retryable,
        )

    @staticmethod
    def _extract_task_id(data: object) -> str | None:
        if not isinstance(data, dict) or data.get("error"):
            return None
        result = data.get("result")
        if isinstance(result, (str, int)) and not isinstance(result, bool):
            return str(result)
        if not isinstance(result, dict):
            return None
        task = result.get("task")
        if isinstance(task, dict):
            value = task.get("id") or task.get("ID")
        else:
            value = result.get("id") or result.get("ID")
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return str(value)
        return None

    def close(self) -> None:
        self._client.close()
