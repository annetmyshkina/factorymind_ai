from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.database import get_db

router = APIRouter()


@router.get("/health", tags=["Health"])
async def health_check() -> dict[str, str]:
    """Проверяет, что процесс API жив и способен отвечать на HTTP-запросы."""
    return {"status": "ok"}


@router.get("/ready", tags=["Health"])
def readiness_check(db: Session = Depends(get_db)) -> dict[str, str]:
    """Проверяет готовность API обслуживать запросы с доступом к PostgreSQL."""
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="База данных недоступна",
        ) from exc
    return {"status": "ready"}
