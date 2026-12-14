"""Выполнение вызовов LLM с записью в журнал."""

import time
from uuid import UUID

import structlog
from sqlalchemy.orm import Session

from app.ai.contracts import ChatMessage, normalize_token_count
from app.ai.errors import LLMProviderError, UnexpectedLLMCallError
from app.ai.models import LLMCall
from app.ai.providers.base import LLMProvider
from app.observability.metrics import observe_llm_call

logger = structlog.get_logger(__name__)


def _messages_payload(messages: list[ChatMessage]) -> list[dict[str, str]]:
    return [{"role": message.role, "content": message.content} for message in messages]


def _parameters(
    temperature: float,
    max_tokens: int | None,
) -> dict[str, object]:
    return {"temperature": temperature, "max_tokens": max_tokens}


def _observe_saved_call(call: LLMCall) -> None:
    """Не позволяет сбою telemetry изменить результат сохранённого вызова."""
    try:
        observe_llm_call(
            provider=call.provider,
            status=call.status,
            latency_ms=call.latency_ms,
            error_type=call.error_type,
            prompt_tokens=call.prompt_tokens,
            completion_tokens=call.completion_tokens,
        )
    except Exception:
        logger.exception("llm_call_metrics_failed", call_id=call.id)


def execute_call(
    db: Session,
    provider: LLMProvider,
    messages: list[ChatMessage],
    *,
    temperature: float = 0.0,
    max_tokens: int | None = None,
    prompt_version: str | None = None,
    experiment_run_id: int | None = None,
    experiment_attempt: int | None = None,
    lease_token: UUID | None = None,
) -> LLMCall:
    """Выполняет вызов провайдера и сохраняет его в журнал.

    Ошибочные вызовы тоже сохраняются: без них нельзя оценить надёжность
    провайдера. HTTP-код по статусу вызова выбирает API-слой.
    """
    started = time.perf_counter()

    try:
        response = provider.chat(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    except LLMProviderError as exc:
        call = LLMCall(
            provider=provider.name,
            model=provider.model,
            prompt_version=prompt_version,
            experiment_run_id=experiment_run_id,
            experiment_attempt=experiment_attempt,
            lease_token=lease_token,
            request_messages=_messages_payload(messages),
            parameters=_parameters(temperature, max_tokens),
            status="error",
            error_type=exc.code,
            error_message=str(exc),
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        db.add(call)
        db.commit()
        _observe_saved_call(call)
        db.refresh(call)

        logger.warning(
            "llm_call_failed",
            call_id=call.id,
            provider=call.provider,
            error_type=call.error_type,
        )
        return call
    except Exception:
        call = LLMCall(
            provider=provider.name,
            model=provider.model,
            prompt_version=prompt_version,
            experiment_run_id=experiment_run_id,
            experiment_attempt=experiment_attempt,
            lease_token=lease_token,
            request_messages=_messages_payload(messages),
            parameters=_parameters(temperature, max_tokens),
            status="error",
            error_type="unexpected_error",
            error_message="Непредвиденная ошибка при вызове LLM-провайдера",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        call_id: int | None = None
        try:
            db.add(call)
            db.commit()
            call_id = call.id
            _observe_saved_call(call)
            logger.error(
                "llm_call_unexpected_error",
                call_id=call.id,
                provider=call.provider,
                error_type=call.error_type,
            )
        except Exception:
            db.rollback()
            logger.error(
                "llm_call_unexpected_error_persistence_failed",
                provider=provider.name,
            )
        raise UnexpectedLLMCallError(call_id) from None

    call = LLMCall(
        provider=response.provider,
        model=response.model,
        prompt_version=prompt_version,
        experiment_run_id=experiment_run_id,
        experiment_attempt=experiment_attempt,
        lease_token=lease_token,
        request_messages=_messages_payload(messages),
        parameters=_parameters(temperature, max_tokens),
        response_text=response.content,
        status="success",
        latency_ms=response.latency_ms,
        prompt_tokens=normalize_token_count(response.usage.prompt_tokens),
        completion_tokens=normalize_token_count(response.usage.completion_tokens),
    )
    db.add(call)
    db.commit()
    _observe_saved_call(call)
    db.refresh(call)

    logger.info(
        "llm_call_succeeded",
        call_id=call.id,
        provider=call.provider,
        model=call.model,
        latency_ms=call.latency_ms,
    )
    return call
