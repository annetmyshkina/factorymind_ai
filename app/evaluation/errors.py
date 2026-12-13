"""Общие ошибки и безопасная загрузка детерминированных benchmark-suite."""

import hashlib
import json
from pathlib import Path

from pydantic import BaseModel

MAX_BENCHMARK_FILE_BYTES = 2 * 1024 * 1024


class BenchmarkError(ValueError):
    """Benchmark некорректен или не соответствует подготовленному корпусу."""


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Недопустимая JSON-константа: {value}")


def loads_strict_json(value: str | bytes) -> object:
    """Читает только стандартный JSON, отклоняя NaN и Infinity."""
    return json.loads(value, parse_constant=_reject_json_constant)


def load_benchmark_json(path: Path) -> object:
    """Загружает benchmark с фиксированным пределом размера."""
    try:
        with path.open("rb") as source:
            content = source.read(MAX_BENCHMARK_FILE_BYTES + 1)
    except OSError as exc:
        raise BenchmarkError(f"Не удалось прочитать benchmark: {path}") from exc
    if len(content) > MAX_BENCHMARK_FILE_BYTES:
        raise BenchmarkError(
            f"Benchmark превышает {MAX_BENCHMARK_FILE_BYTES} байт: {path}",
        )
    try:
        return loads_strict_json(content)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise BenchmarkError(f"Не удалось прочитать benchmark: {path}") from exc


def benchmark_suite_sha256(suite: BaseModel) -> str:
    """Хеширует каноническое валидированное содержимое suite."""
    canonical = json.dumps(
        suite.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
