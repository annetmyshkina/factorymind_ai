"""Вспомогательные функции провайдеров."""

import json
import time

import httpx2

from app.ai.contracts import normalize_token_count
from app.ai.errors import LLMResponseError

MAX_LLM_RESPONSE_BYTES = 1024 * 1024


def elapsed_ms(started: float) -> int:
    """Возвращает прошедшее время в миллисекундах."""
    return int((time.perf_counter() - started) * 1000)


def optional_int(value: object) -> int | None:
    """Возвращает только правдоподобный неотрицательный token usage."""
    return normalize_token_count(value)


def read_limited_json(
    response: httpx2.Response,
    *,
    provider: str,
    source: str,
) -> object:
    """Читает JSON-ответ, не позволяя провайдеру занять память без лимита."""
    content_length = response.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > MAX_LLM_RESPONSE_BYTES:
                raise LLMResponseError(
                    f"{source} вернул слишком большой ответ",
                    provider=provider,
                )
        except ValueError:
            pass

    payload = bytearray()
    for chunk in response.iter_bytes():
        if len(payload) + len(chunk) > MAX_LLM_RESPONSE_BYTES:
            raise LLMResponseError(
                f"{source} вернул слишком большой ответ",
                provider=provider,
            )
        payload.extend(chunk)

    try:
        return json.loads(payload)
    except (UnicodeDecodeError, ValueError) as exc:
        raise LLMResponseError(
            f"{source} вернул не-JSON ответ",
            provider=provider,
        ) from exc
