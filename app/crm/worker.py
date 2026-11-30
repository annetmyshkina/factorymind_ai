"""Отдельный процесс синхронизации критических инцидентов с CRM."""

import os
import signal
import socket
from threading import Event
from uuid import uuid4

import structlog
from prometheus_client import start_http_server

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import configure_logging
from app.crm.base import CRMTaskProvider
from app.crm.factory import build_crm_providers
from app.crm.queue import (
    process_next_crm_task,
    recover_expired_crm_tasks,
    update_crm_queue_metrics,
)
from app.observability.metrics import (
    CRM_WORKER_ITERATION_ERRORS,
    CRM_WORKER_UP,
)

logger = structlog.get_logger(__name__)


def make_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid4().hex[:8]}"


def run_worker(
    stop_event: Event,
    providers: dict[str, CRMTaskProvider],
    *,
    worker_id: str | None = None,
) -> None:
    resolved_worker_id = worker_id or make_worker_id()
    logger.info(
        "crm_worker_started",
        worker_id=resolved_worker_id,
        providers=sorted(providers),
    )
    CRM_WORKER_UP.set(1)
    try:
        while not stop_event.is_set():
            try:
                with SessionLocal() as db:
                    recover_expired_crm_tasks(db)
                processed = process_next_crm_task(
                    SessionLocal,
                    resolved_worker_id,
                    providers,
                )
                with SessionLocal() as db:
                    update_crm_queue_metrics(db)
            except Exception:
                CRM_WORKER_ITERATION_ERRORS.inc()
                logger.exception(
                    "crm_worker_iteration_failed",
                    worker_id=resolved_worker_id,
                )
                processed = False
            if not processed:
                stop_event.wait(settings.crm_worker_poll_seconds)
    finally:
        CRM_WORKER_UP.set(0)
    logger.info("crm_worker_stopped", worker_id=resolved_worker_id)


def main() -> None:
    configure_logging()
    providers = build_crm_providers(settings)
    if not providers:
        logger.warning("crm_integrations_disabled")
        return
    stop_event = Event()

    def request_stop(signum: int, frame: object) -> None:
        del signum, frame
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    metrics_server, metrics_thread = start_http_server(
        settings.crm_worker_metrics_port,
        addr=settings.crm_worker_metrics_host,
    )
    try:
        run_worker(stop_event, providers)
    finally:
        for provider in providers.values():
            provider.close()
        metrics_server.shutdown()
        metrics_server.server_close()
        metrics_thread.join(timeout=5)


if __name__ == "__main__":
    main()
