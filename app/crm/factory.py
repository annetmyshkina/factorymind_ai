from app.core.config import Settings
from app.crm.amocrm import AmoCRMProvider
from app.crm.base import CRMTaskProvider
from app.crm.bitrix24 import Bitrix24Provider


def build_crm_providers(settings: Settings) -> dict[str, CRMTaskProvider]:
    """Создаёт только включённые и уже проверенные конфигурацией адаптеры."""
    providers: dict[str, CRMTaskProvider] = {}
    if settings.bitrix24_enabled:
        webhook = settings.bitrix24_webhook_url
        responsible_id = settings.bitrix24_responsible_id
        assert webhook is not None and responsible_id is not None
        providers["bitrix24"] = Bitrix24Provider(
            webhook_url=webhook.get_secret_value(),
            responsible_id=responsible_id,
            timeout=settings.crm_timeout_seconds,
        )
    if settings.amocrm_enabled:
        token = settings.amocrm_access_token
        base_url = settings.amocrm_base_url
        assert token is not None and base_url is not None
        providers["amocrm"] = AmoCRMProvider(
            base_url=base_url,
            access_token=token.get_secret_value(),
            responsible_user_id=settings.amocrm_responsible_user_id,
            timeout=settings.crm_timeout_seconds,
        )
    return providers
