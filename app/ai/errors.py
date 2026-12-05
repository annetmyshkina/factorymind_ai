"""Ошибки взаимодействия с провайдерами LLM."""


class LLMProviderError(Exception):
    """Провайдер LLM недоступен или вернул ошибку."""

    code = "provider_error"
    retryable = True

    def __init__(self, message: str, *, provider: str) -> None:
        super().__init__(message)
        self.provider = provider


class LLMTimeoutError(LLMProviderError):
    """Провайдер не ответил за отведённое время."""

    code = "timeout"


class LLMResponseError(LLMProviderError):
    """Ответ провайдера не соответствует ожидаемому формату."""

    code = "response_error"
    retryable = False


class LLMRequestError(LLMProviderError):
    """Провайдер отклонил заведомо некорректный запрос."""

    code = "request_error"
    retryable = False


class LLMRateLimitError(LLMProviderError):
    """Провайдер временно ограничил частоту запросов."""

    code = "rate_limit"


class UnknownProviderError(ValueError):
    """Запрошен неизвестный провайдер LLM."""


class ProviderNotConfiguredError(ValueError):
    """Для провайдера не заданы обязательные настройки."""


class ModelNotAllowedError(ValueError):
    """Модель не входит в разрешённый набор."""


class UnexpectedLLMCallError(RuntimeError):
    """Неожиданный сбой LLM-вызова с ID безопасно сохранённой записи."""

    def __init__(self, call_id: int | None) -> None:
        super().__init__("Непредвиденная ошибка при вызове LLM-провайдера")
        self.call_id = call_id
