"""Отдельный worker, фиксирующий разрывы доставки телеметрии."""

import signal
from threading import Event

import structlog

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.logging import configure_logging
from app.telemetry.health import detect_outages

logger = structlog.get_logger(__name__)


def run_worker(stop_event: Event) -> None:
    logger.info("telemetry_health_worker_started")
    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                created = detect_outages(db)
            if created:
                logger.warning("telemetry_outages_detected", count=created)
        except Exception:
            logger.exception("telemetry_health_worker_iteration_failed")
        stop_event.wait(settings.telemetry_health_worker_poll_seconds)
    logger.info("telemetry_health_worker_stopped")


def main() -> None:
    """CLI entry point: ``python -m app.telemetry.health_worker``."""
    configure_logging()
    stop_event = Event()

    def request_stop(signum: int, frame: object) -> None:
        del signum, frame
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    run_worker(stop_event)


if __name__ == "__main__":
    main()
