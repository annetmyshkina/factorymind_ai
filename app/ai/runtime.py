"""Общие process-local ограничения пользовательских LLM-вызовов."""

from app.ai.limits import LLMCallLimiter
from app.core.config import settings

llm_call_limiter = LLMCallLimiter(
    calls_per_minute=settings.llm_api_calls_per_minute,
    max_concurrent_calls=settings.llm_api_max_concurrent_calls,
)
