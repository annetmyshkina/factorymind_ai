"""Технические endpoints эксплуатационной наблюдаемости."""

from ipaddress import ip_address

from fastapi import APIRouter, HTTPException, Request, Response, status
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.core.config import settings

router = APIRouter()


def _metrics_client_allowed(host: str | None) -> bool:
    if settings.environment == "test":
        return True
    if host is None:
        return False
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics(request: Request) -> Response:
    """Возвращает метрики текущего API-процесса в формате Prometheus."""
    client_host = request.client.host if request.client is not None else None
    if not _metrics_client_allowed(client_host):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Метрики доступны только с loopback-интерфейса",
        )
    return Response(content=generate_latest(), media_type=CONTENT_TYPE_LATEST)
