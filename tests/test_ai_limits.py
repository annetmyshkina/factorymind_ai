import pytest

from app.ai.limits import LLMCallLimiter, LLMCallLimitError


def test_llm_call_limiter_enforces_per_user_rate() -> None:
    now = [100.0]
    limiter = LLMCallLimiter(
        calls_per_minute=2,
        max_concurrent_calls=2,
        clock=lambda: now[0],
    )

    with limiter.acquire(1):
        pass
    with limiter.acquire(1):
        pass

    with pytest.raises(LLMCallLimitError, match="за минуту"):
        with limiter.acquire(1):
            pass

    now[0] += 61
    with limiter.acquire(1):
        pass


def test_llm_call_limiter_enforces_process_concurrency() -> None:
    limiter = LLMCallLimiter(
        calls_per_minute=10,
        max_concurrent_calls=1,
    )

    with limiter.acquire(1):
        with pytest.raises(LLMCallLimitError, match="слоты"):
            with limiter.acquire(2):
                pass

    with limiter.acquire(2):
        pass
