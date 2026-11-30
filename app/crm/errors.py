class CRMDeliveryError(Exception):
    """Безопасная ошибка CRM API без токенов и адресов подключения."""

    def __init__(self, provider: str, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.provider = provider
        self.retryable = retryable
