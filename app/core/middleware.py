import time
import uuid

import structlog
from starlette.responses import JSONResponse

from app.observability.metrics import observe_http_request

logger = structlog.get_logger(__name__)

REQUEST_ID_HEADER = "x-request-id"
_MAX_REQUEST_ID_LEN = 64


class RequestBodyTooLargeError(Exception):
    """Внутренний сигнал об остановке чтения слишком большого request body."""


class RequestBodyLimitMiddleware:
    """Ограничивает body выбранного маршрута до multipart parsing."""

    def __init__(
        self,
        app,
        *,
        max_body_bytes: int,
        path_prefix: str,
        path_suffix: str,
    ) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.path_prefix = path_prefix
        self.path_suffix = path_suffix

    def _applies(self, scope: dict) -> bool:
        path = scope.get("path", "")
        return (
            scope.get("type") == "http"
            and scope.get("method") == "POST"
            and path.startswith(self.path_prefix)
            and path.endswith(self.path_suffix)
        )

    async def __call__(self, scope, receive, send) -> None:
        if not self._applies(scope):
            await self.app(scope, receive, send)
            return

        content_length = _get_header(scope, b"content-length")
        if content_length is not None:
            try:
                declared_size = int(content_length)
            except ValueError:
                declared_size = 0
            if declared_size > self.max_body_bytes:
                await self._reject(scope, receive, send)
                return

        received_size = 0

        async def limited_receive():
            nonlocal received_size
            message = await receive()
            if message["type"] == "http.request":
                received_size += len(message.get("body", b""))
                if received_size > self.max_body_bytes:
                    raise RequestBodyTooLargeError
            return message

        try:
            await self.app(scope, limited_receive, send)
        except RequestBodyTooLargeError:
            await self._reject(scope, receive, send)

    @staticmethod
    async def _reject(scope, receive, send) -> None:
        response = JSONResponse(
            {"detail": "Размер запроса превышает допустимый лимит"},
            status_code=413,
        )
        await response(scope, receive, send)


def _get_header(scope: dict, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def _safe_request_id(raw: str | None) -> str:
    """Принимаем входящий ID, только если он безопасен и разумной длины."""
    if raw and len(raw) <= _MAX_REQUEST_ID_LEN and raw.isprintable() and " " not in raw:
        return raw
    return str(uuid.uuid4())


class RequestContextMiddleware:
    """Pure ASGI middleware: request_id + контекст оборудования в structlog."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _safe_request_id(_get_header(scope, REQUEST_ID_HEADER.encode()))

        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            path=scope.get("path"),
            method=scope.get("method"),
        )

        # Идентификаторы оборудования/датчика от шлюза — сразу в контекст,
        # чтобы все последующие логи (включая вызовы ИИ) их содержали.
        equipment_id = _get_header(scope, b"x-equipment-id")
        sensor_id = _get_header(scope, b"x-sensor-id")
        if equipment_id:
            structlog.contextvars.bind_contextvars(equipment_id=equipment_id)
        if sensor_id:
            structlog.contextvars.bind_contextvars(sensor_id=sensor_id)

        status_code: int | None = None
        start = time.perf_counter()

        async def send_wrapper(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = list(message.get("headers", []))
                headers.append((REQUEST_ID_HEADER.encode(), request_id.encode()))
                message["headers"] = headers
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            status_code = status_code or 500
            logger.exception(
                "http_request_failed",
                duration_ms=round((time.perf_counter() - start) * 1000, 1),
            )
            raise
        else:
            logger.info(
                "http_request",
                status=status_code,
                duration_ms=round((time.perf_counter() - start) * 1000, 1),
            )
        finally:
            if scope.get("path") != "/metrics":
                route = scope.get("route")
                route_template = getattr(route, "path", None) or "unmatched"
                observe_http_request(
                    method=scope.get("method", "UNKNOWN"),
                    route=route_template,
                    status_code=status_code or 500,
                    duration_seconds=time.perf_counter() - start,
                )
            structlog.contextvars.clear_contextvars()
