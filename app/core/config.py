from ipaddress import ip_address
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "FactoryMind AI"
    app_version: str = "0.1.0"
    environment: str

    postgres_user: str = "factorymind"
    postgres_password: str
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "factorymind"

    auth_jwt_secret: SecretStr = SecretStr(
        "development-only-factorymind-secret-change-before-production",
    )
    auth_jwt_issuer: str = "factorymind-ai"
    auth_jwt_audience: str = "factorymind-api"
    auth_access_token_minutes: int = Field(default=30, gt=0, le=1440)
    auth_bootstrap_enabled: bool = True
    auth_bootstrap_username: str = "admin"
    auth_bootstrap_password: SecretStr = SecretStr("admin")

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_telemetry_topic: str = "factorymind/equipment/+/telemetry"
    mqtt_subscriber_password: SecretStr
    mqtt_max_messages_per_second: int = Field(default=100, gt=0, le=10_000)
    telemetry_health_worker_poll_seconds: float = Field(default=5.0, gt=0)

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5:7b"

    compatible_base_url: str | None = None
    compatible_model: str | None = None
    compatible_api_key: SecretStr | None = None
    compatible_auth_scheme: str = "Bearer"

    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    llm_allowed_models: list[str] = Field(default_factory=list)
    llm_api_calls_per_minute: int = Field(default=20, gt=0, le=10_000)
    llm_api_max_concurrent_calls: int = Field(default=2, gt=0, le=100)
    experiment_worker_lease_seconds: int = Field(default=120, gt=0)
    experiment_worker_poll_seconds: float = Field(default=1.0, gt=0)
    experiment_max_attempts: int = Field(default=3, gt=0, le=10)
    experiment_retry_base_seconds: int = Field(default=5, gt=0)
    experiment_max_active_runs: int = Field(default=100, gt=0, le=10_000)
    experiment_max_runs_per_hour: int = Field(default=50, gt=0, le=10_000)
    experiment_worker_metrics_host: str = "127.0.0.1"
    experiment_worker_metrics_port: int = Field(default=9101, ge=1, le=65535)

    telegram_notifications_enabled: bool = False
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    telegram_api_base_url: str = "https://api.telegram.org"
    telegram_timeout_seconds: float = Field(default=10.0, gt=0)
    public_app_base_url: str | None = None
    notification_worker_lease_seconds: int = Field(default=30, gt=0)
    notification_worker_poll_seconds: float = Field(default=1.0, gt=0)
    notification_max_attempts: int = Field(default=3, gt=0, le=10)
    notification_retry_base_seconds: int = Field(default=5, gt=0)
    notification_worker_metrics_host: str = "127.0.0.1"
    notification_worker_metrics_port: int = Field(default=9102, ge=1, le=65535)

    bitrix24_enabled: bool = False
    bitrix24_webhook_url: SecretStr | None = None
    bitrix24_responsible_id: int | None = Field(default=None, gt=0)

    amocrm_enabled: bool = False
    amocrm_base_url: str | None = None
    amocrm_access_token: SecretStr | None = None
    amocrm_responsible_user_id: int | None = Field(default=None, gt=0)

    crm_task_deadline_minutes: int = Field(default=60, gt=0, le=10080)
    crm_timeout_seconds: float = Field(default=10.0, gt=0)
    crm_worker_lease_seconds: int = Field(default=30, gt=0)
    crm_worker_poll_seconds: float = Field(default=1.0, gt=0)
    crm_max_attempts: int = Field(default=3, gt=0)
    crm_retry_base_seconds: int = Field(default=5, gt=0)
    crm_worker_metrics_host: str = "127.0.0.1"
    crm_worker_metrics_port: int = Field(default=9103, ge=1, le=65535)

    @model_validator(mode="after")
    def lease_covers_llm_timeout(self) -> "Settings":
        if len(self.auth_jwt_secret.get_secret_value()) < 32:
            raise ValueError("AUTH_JWT_SECRET должен содержать не менее 32 символов")
        if self.environment not in {"development", "test"}:
            if self.auth_jwt_secret.get_secret_value().startswith(
                "development-only-",
            ):
                raise ValueError(
                    "AUTH_JWT_SECRET должен быть заменён вне development/test",
                )
            if self.auth_bootstrap_enabled:
                raise ValueError(
                    "AUTH_BOOTSTRAP_ENABLED должен быть false вне development/test",
                )
        if self.experiment_worker_lease_seconds <= self.llm_timeout_seconds:
            raise ValueError(
                "EXPERIMENT_WORKER_LEASE_SECONDS должен быть больше "
                "LLM_TIMEOUT_SECONDS",
            )
        if self.compatible_auth_scheme not in {"Bearer", "Api-Key"}:
            raise ValueError(
                "COMPATIBLE_AUTH_SCHEME должен быть Bearer или Api-Key",
            )
        if any(
            not model.strip() or len(model) > 100 for model in self.llm_allowed_models
        ):
            raise ValueError(
                "LLM_ALLOWED_MODELS должен содержать непустые имена до 100 символов",
            )
        self.llm_allowed_models = [model.strip() for model in self.llm_allowed_models]
        if self.compatible_base_url:
            parsed_url = urlsplit(self.compatible_base_url)
            if parsed_url.scheme not in {"http", "https"} or not parsed_url.hostname:
                raise ValueError(
                    "COMPATIBLE_BASE_URL должен быть HTTP(S)-адресом",
                )
            if parsed_url.username or parsed_url.password:
                raise ValueError(
                    "COMPATIBLE_BASE_URL не должен содержать credentials",
                )
            local_host = parsed_url.hostname == "localhost"
            try:
                local_host = local_host or ip_address(parsed_url.hostname).is_loopback
            except ValueError:
                pass
            if (
                self.environment not in {"development", "test"}
                and parsed_url.scheme != "https"
                and not local_host
            ):
                raise ValueError(
                    "COMPATIBLE_BASE_URL должен использовать HTTPS "
                    "вне development/test",
                )
        token_value = (
            self.telegram_bot_token.get_secret_value().strip()
            if self.telegram_bot_token is not None
            else ""
        )
        chat_id = self.telegram_chat_id.strip() if self.telegram_chat_id else ""
        if self.telegram_notifications_enabled and (not token_value or not chat_id):
            raise ValueError(
                "Для Telegram-уведомлений нужны TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID",
            )
        telegram_url = urlsplit(self.telegram_api_base_url)
        try:
            telegram_port = telegram_url.port
        except ValueError as exc:
            raise ValueError(
                "TELEGRAM_API_BASE_URL содержит некорректный порт",
            ) from exc
        if (
            telegram_url.scheme not in {"http", "https"}
            or not telegram_url.hostname
            or telegram_url.username
            or telegram_url.password
            or telegram_url.query
            or telegram_url.fragment
            or telegram_url.path not in {"", "/"}
        ):
            raise ValueError(
                "TELEGRAM_API_BASE_URL должен быть корневым HTTP(S)-адресом "
                "без credentials, query и fragment",
            )
        if self.environment not in {"development", "test"} and (
            telegram_url.scheme != "https"
            or telegram_url.hostname.lower() != "api.telegram.org"
            or telegram_port not in {None, 443}
        ):
            raise ValueError(
                "TELEGRAM_API_BASE_URL вне development/test должен указывать "
                "на https://api.telegram.org",
            )
        self.telegram_api_base_url = self.telegram_api_base_url.rstrip("/")
        if self.telegram_bot_token is not None:
            self.telegram_bot_token = SecretStr(token_value)
        if self.telegram_chat_id is not None:
            self.telegram_chat_id = chat_id
        if self.notification_worker_lease_seconds <= self.telegram_timeout_seconds:
            raise ValueError(
                "NOTIFICATION_WORKER_LEASE_SECONDS должен быть больше "
                "TELEGRAM_TIMEOUT_SECONDS",
            )
        bitrix_url = (
            self.bitrix24_webhook_url.get_secret_value().strip()
            if self.bitrix24_webhook_url is not None
            else ""
        )
        if self.bitrix24_enabled and (
            not bitrix_url or self.bitrix24_responsible_id is None
        ):
            raise ValueError(
                "Для Bitrix24 нужны BITRIX24_WEBHOOK_URL и BITRIX24_RESPONSIBLE_ID",
            )
        if self.bitrix24_enabled and not bitrix_url.startswith("https://"):
            raise ValueError("BITRIX24_WEBHOOK_URL должен использовать HTTPS")
        amo_url = self.amocrm_base_url.strip() if self.amocrm_base_url else ""
        amo_token = (
            self.amocrm_access_token.get_secret_value().strip()
            if self.amocrm_access_token is not None
            else ""
        )
        if self.amocrm_enabled and (not amo_url or not amo_token):
            raise ValueError(
                "Для amoCRM нужны AMOCRM_BASE_URL и AMOCRM_ACCESS_TOKEN",
            )
        if self.amocrm_enabled and not amo_url.startswith("https://"):
            raise ValueError("AMOCRM_BASE_URL должен использовать HTTPS")
        if self.crm_worker_lease_seconds <= self.crm_timeout_seconds:
            raise ValueError(
                "CRM_WORKER_LEASE_SECONDS должен быть больше CRM_TIMEOUT_SECONDS",
            )
        return self


settings = Settings()
