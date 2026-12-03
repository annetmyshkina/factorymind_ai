"""Фабрика адаптеров LLM-провайдеров."""

import httpx2

from app.ai.errors import (
    ModelNotAllowedError,
    ProviderNotConfiguredError,
    UnknownProviderError,
)
from app.ai.providers.base import LLMProvider
from app.ai.providers.compatible import CompatibleProvider
from app.ai.providers.ollama import OllamaProvider
from app.core.config import Settings


def build_provider(
    name: str,
    settings: Settings,
    *,
    model: str | None = None,
    transport: httpx2.BaseTransport | None = None,
) -> LLMProvider:
    """Создаёт провайдера по имени, используя настройки приложения.

    model переопределяет модель по умолчанию, transport подменяет
    HTTP-транспорт в тестах.
    """

    def resolve_model(default: str | None) -> str:
        resolved = model or default
        if not resolved:
            raise ProviderNotConfiguredError(
                "Не задана модель провайдера",
            )
        allowed = {item for item in [default, *settings.llm_allowed_models] if item}
        if model is not None and resolved not in allowed:
            raise ModelNotAllowedError(
                f"Модель {resolved!r} не входит в разрешённый набор",
            )
        return resolved

    if name == "ollama":
        return OllamaProvider(
            base_url=settings.ollama_base_url,
            model=resolve_model(settings.ollama_model),
            timeout=settings.llm_timeout_seconds,
            transport=transport,
        )

    if name == "compatible":
        base_url = settings.compatible_base_url
        if not base_url:
            raise ProviderNotConfiguredError(
                "Не задан COMPATIBLE_BASE_URL",
            )

        resolved_model = resolve_model(settings.compatible_model)

        return CompatibleProvider(
            base_url=base_url,
            model=resolved_model,
            api_key=(
                settings.compatible_api_key.get_secret_value()
                if settings.compatible_api_key is not None
                else None
            ),
            auth_scheme=settings.compatible_auth_scheme,
            timeout=settings.llm_timeout_seconds,
            transport=transport,
        )

    raise UnknownProviderError(f"Неизвестный провайдер LLM: {name}")
