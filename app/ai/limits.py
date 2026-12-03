"""Локальные лимиты прямых LLM-вызовов через API."""

import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Lock


class LLMCallLimitError(RuntimeError):
    """Вызов отклонён локальным лимитом API."""


class LLMCallLimiter:
    """Ограничивает частоту по пользователю и общее число активных вызовов.

    Лимит действует в пределах одного процесса API. Для нескольких
    replicas внешний gateway должен добавлять общий распределённый лимит.
    """

    def __init__(
        self,
        *,
        calls_per_minute: int,
        max_concurrent_calls: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._calls_per_minute = calls_per_minute
        self._max_concurrent_calls = max_concurrent_calls
        self._clock = clock
        self._lock = Lock()
        self._calls: dict[int, deque[float]] = {}
        self._active_calls = 0

    def _prune(self, now: float) -> None:
        cutoff = now - 60
        for user_id, timestamps in list(self._calls.items()):
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if not timestamps:
                del self._calls[user_id]

    @contextmanager
    def acquire(self, user_id: int) -> Iterator[None]:
        now = self._clock()
        with self._lock:
            self._prune(now)
            timestamps = self._calls.setdefault(user_id, deque())
            if len(timestamps) >= self._calls_per_minute:
                raise LLMCallLimitError(
                    "Превышен лимит LLM-вызовов за минуту",
                )
            if self._active_calls >= self._max_concurrent_calls:
                raise LLMCallLimitError(
                    "Все слоты LLM-вызовов заняты",
                )
            timestamps.append(now)
            self._active_calls += 1

        try:
            yield
        finally:
            with self._lock:
                self._active_calls -= 1
