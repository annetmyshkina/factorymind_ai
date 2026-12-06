from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI

from app.api.router import api_router
from app.auth.service import ensure_bootstrap_admin
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import configure_logging
from app.core.middleware import RequestBodyLimitMiddleware, RequestContextMiddleware
from app.frontend import mount_frontend
from app.knowledge.service import MAX_KNOWLEDGE_UPLOAD_BODY_BYTES
from app.telemetry.mqtt.client import MQTTSubscriber

configure_logging()

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    subscriber: MQTTSubscriber | None = None

    if settings.environment != "test":
        if settings.auth_bootstrap_enabled:
            with SessionLocal() as db:
                admin, created = ensure_bootstrap_admin(
                    db,
                    username=settings.auth_bootstrap_username,
                    password=settings.auth_bootstrap_password.get_secret_value(),
                )
            if created:
                logger.warning(
                    "development_admin_created",
                    username=admin.username,
                )
        subscriber = MQTTSubscriber(
            session_factory=SessionLocal,
            host=settings.mqtt_host,
            port=settings.mqtt_port,
            topic=settings.mqtt_telemetry_topic,
            password=settings.mqtt_subscriber_password.get_secret_value(),
            max_messages_per_second=settings.mqtt_max_messages_per_second,
        )
        subscriber.start()
        app.state.mqtt_client = subscriber
        logger.info("mqtt_connected")

    try:
        yield
    finally:
        if subscriber is not None:
            subscriber.stop()
            logger.info("mqtt_disconnected")


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    lifespan=lifespan,
)

app.add_middleware(RequestContextMiddleware)
app.add_middleware(
    RequestBodyLimitMiddleware,
    max_body_bytes=MAX_KNOWLEDGE_UPLOAD_BODY_BYTES,
    path_prefix="/knowledge/documents/",
    path_suffix="/versions",
)
app.include_router(api_router)
mount_frontend(app)
