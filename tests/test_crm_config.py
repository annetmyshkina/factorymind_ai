import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.crm.factory import build_crm_providers


def _settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, postgres_password="test", **overrides)


def test_bitrix24_enabled_requires_webhook_and_responsible() -> None:
    with pytest.raises(ValidationError, match="BITRIX24_WEBHOOK_URL"):
        _settings(bitrix24_enabled=True)
    with pytest.raises(ValidationError, match="BITRIX24_RESPONSIBLE_ID"):
        _settings(
            bitrix24_enabled=True,
            bitrix24_webhook_url="https://bitrix.example/rest/1/token",
        )


def test_amocrm_enabled_requires_url_and_token() -> None:
    with pytest.raises(ValidationError, match="AMOCRM_BASE_URL"):
        _settings(amocrm_enabled=True)
    with pytest.raises(ValidationError, match="AMOCRM_ACCESS_TOKEN"):
        _settings(amocrm_enabled=True, amocrm_base_url="https://amo.example")


def test_crm_lease_must_cover_http_timeout() -> None:
    with pytest.raises(ValidationError, match="CRM_WORKER_LEASE_SECONDS"):
        _settings(crm_timeout_seconds=30, crm_worker_lease_seconds=30)


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "bitrix24_enabled": True,
            "bitrix24_webhook_url": "http://bitrix.example/rest/1/token",
            "bitrix24_responsible_id": 1,
        },
        {
            "amocrm_enabled": True,
            "amocrm_base_url": "http://amo.example",
            "amocrm_access_token": "token",
        },
    ],
)
def test_crm_connections_require_https(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="HTTPS"):
        _settings(**overrides)


def test_factory_builds_both_enabled_providers() -> None:
    providers = build_crm_providers(
        _settings(
            bitrix24_enabled=True,
            bitrix24_webhook_url="https://bitrix.example/rest/1/token",
            bitrix24_responsible_id=1,
            amocrm_enabled=True,
            amocrm_base_url="https://amo.example",
            amocrm_access_token="token",
        ),
    )
    try:
        assert set(providers) == {"bitrix24", "amocrm"}
    finally:
        for provider in providers.values():
            provider.close()
