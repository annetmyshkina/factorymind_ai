from typing import Any

import httpx2

from app.crm.errors import CRMDeliveryError


def request_json(
    client: httpx2.Client,
    provider: str,
    method: str,
    path: str,
    **kwargs: Any,
) -> object:
    """Выполняет CRM-запрос и классифицирует ошибки без утечки секретного URL."""
    try:
        response = client.request(method, path, **kwargs)
    except httpx2.TimeoutException as exc:
        raise CRMDeliveryError(
            provider,
            f"{provider} не ответил за отведённое время",
            retryable=True,
        ) from exc
    except httpx2.HTTPError as exc:
        raise CRMDeliveryError(
            provider,
            f"Не удалось подключиться к {provider}",
            retryable=True,
        ) from exc

    if response.status_code >= 400:
        retryable = response.status_code in {408, 425, 429} or (
            response.status_code >= 500
        )
        raise CRMDeliveryError(
            provider,
            f"{provider} API вернул HTTP {response.status_code}",
            retryable=retryable,
        )
    try:
        return response.json()
    except ValueError as exc:
        raise CRMDeliveryError(
            provider,
            f"{provider} API вернул некорректный JSON",
            retryable=True,
        ) from exc
