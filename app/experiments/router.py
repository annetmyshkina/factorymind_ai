"""API экспериментов, результатов и сравнительных отчётов."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.ai.models import Experiment
from app.ai.schemas import (
    ExperimentCreate,
    ExperimentDetailResponse,
    ExperimentReportResponse,
)
from app.auth.dependencies import require_admin, require_authenticated, require_engineer
from app.core.database import get_db
from app.experiments.service import (
    ExperimentConflictError,
    ExperimentInputTooLargeError,
    ExperimentQuotaExceededError,
    PromptVersionNotFoundError,
    create_experiment,
    get_experiment_detail,
    get_experiment_report,
)

router = APIRouter(
    prefix="/experiments",
    tags=["Experiments"],
    dependencies=[Depends(require_authenticated)],
)


@router.post(
    "",
    response_model=ExperimentDetailResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_admin)],
)
def create_experiment_endpoint(
    payload: ExperimentCreate,
    db: Session = Depends(get_db),
) -> ExperimentDetailResponse:
    """Атомарно создаёт эксперимент; прогоны заберёт durable worker."""
    try:
        experiment = create_experiment(db, payload)
    except PromptVersionNotFoundError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Версия промпта не найдена",
        ) from None
    except ExperimentConflictError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Конфликт прогонов эксперимента",
        ) from None
    except ExperimentInputTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    except ExperimentQuotaExceededError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": "3600"},
        ) from exc

    return get_experiment_detail(db, experiment)


@router.get(
    "/{experiment_id}/report",
    response_model=ExperimentReportResponse,
    dependencies=[Depends(require_engineer)],
)
def experiment_report_endpoint(
    experiment_id: int,
    db: Session = Depends(get_db),
) -> ExperimentReportResponse:
    """Возвращает сравнительный отчёт с независимыми оценками."""
    experiment = db.get(Experiment, experiment_id)
    if experiment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Эксперимент не найден",
        )
    return get_experiment_report(db, experiment)


@router.get(
    "/{experiment_id}",
    response_model=ExperimentDetailResponse,
    dependencies=[Depends(require_engineer)],
)
def get_experiment_endpoint(
    experiment_id: int,
    db: Session = Depends(get_db),
) -> ExperimentDetailResponse:
    """Возвращает статус и результаты всех прогонов эксперимента."""
    experiment = db.get(Experiment, experiment_id)
    if experiment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Эксперимент не найден",
        )
    return get_experiment_detail(db, experiment)
