"""Минимальный клиент Telegram Bot API для исходящих сообщений."""

import json

import httpx2

from app.notifications.errors import TelegramDeliveryError

MAX_TELEGRAM_RESPONSE_BYTES = 64 * 1024
MAX_TELEGRAM_RETRY_AFTER_SECONDS = 24 * 60 * 60


class _ResponseTooLargeError(Exception):
    pass


def _read_limited_json(response: httpx2.Response) -> object:
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_TELEGRAM_RESPONSE_BYTES:
                raise _ResponseTooLargeError
        except ValueError:
            pass

    payload = bytearray()
    for chunk in response.iter_bytes():
        if len(payload) + len(chunk) > MAX_TELEGRAM_RESPONSE_BYTES:
            raise _ResponseTooLargeError
        payload.extend(chunk)
    return json.loads(payload)


def _retry_after_seconds(data: object) -> int | None:
    if not isinstance(data, dict):
        return None
    parameters = data.get("parameters")
    if not isinstance(parameters, dict):
        return None
    value = parameters.get("retry_after")
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if not 0 < value <= MAX_TELEGRAM_RETRY_AFTER_SECONDS:
        return None
    return value


class TelegramClient:
    """Отправляет plain-text сообщения в один настроенный Telegram-чат."""

    def __init__(
        self,
        *,
        bot_token: str,
        chat_id: str,
        base_url: str = "https://api.telegram.org",
        timeout: float = 10.0,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._bot_token = bot_token
        self._chat_id = chat_id
        self._client = httpx2.Client(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
        )

    def send_message(self, text: str) -> str:
        """Отправляет сообщение и возвращает Telegram message_id."""
        data: object | None = None
        try:
            with self._client.stream(
                "POST",
                f"/bot{self._bot_token}/sendMessage",
                json={
                    "chat_id": self._chat_id,
                    "text": text,
                    "disable_web_page_preview": True,
                },
            ) as response:
                try:
                    data = _read_limited_json(response)
                except (UnicodeDecodeError, ValueError):
                    data = None
                except _ResponseTooLargeError as exc:
                    raise TelegramDeliveryError(
                        "Telegram API вернул слишком большой ответ",
                        retryable=(
                            response.status_code < 400
                            or response.status_code in {408, 429}
                            or response.status_code >= 500
                        ),
                    ) from exc

                if response.status_code >= 400:
                    retryable = (
                        response.status_code in {408, 429}
                        or response.status_code >= 500
                    )
                    raise TelegramDeliveryError(
                        f"Telegram API вернул HTTP {response.status_code}",
                        retryable=retryable,
                        retry_after_seconds=(
                            _retry_after_seconds(data)
                            if response.status_code == 429
                            else None
                        ),
                    )
        except httpx2.TimeoutException as exc:
            raise TelegramDeliveryError(
                "Telegram не ответил за отведённое время",
                retryable=True,
            ) from exc
        except httpx2.HTTPError as exc:
            raise TelegramDeliveryError(
                "Не удалось подключиться к Telegram API",
                retryable=True,
            ) from exc

        if data is None:
            raise TelegramDeliveryError(
                "Telegram API вернул некорректный JSON",
                retryable=True,
            )

        if not isinstance(data, dict) or data.get("ok") is not True:
            error_code = data.get("error_code") if isinstance(data, dict) else None
            numeric_error_code = (
                error_code
                if isinstance(error_code, int) and not isinstance(error_code, bool)
                else None
            )
            retryable = numeric_error_code in {408, 429} or (
                numeric_error_code is not None and numeric_error_code >= 500
            )
            raise TelegramDeliveryError(
                "Telegram API отклонил сообщение",
                retryable=retryable,
                retry_after_seconds=(
                    _retry_after_seconds(data) if numeric_error_code == 429 else None
                ),
            )

        result = data.get("result")
        message_id = result.get("message_id") if isinstance(result, dict) else None
        if (
            isinstance(message_id, bool)
            or not isinstance(message_id, int)
            or message_id <= 0
        ):
            raise TelegramDeliveryError(
                "Telegram API не вернул message_id",
                retryable=True,
            )
        return str(message_id)

    def close(self) -> None:
        self._client.close()
