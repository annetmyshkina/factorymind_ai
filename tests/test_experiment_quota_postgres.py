import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select, text

from app.ai.models import Experiment, ExperimentRun, PromptVersion
from app.ai.schemas import ExperimentCreate
from app.core.database import SessionLocal, engine
from app.experiments.service import (
    ExperimentQuotaExceededError,
    create_experiment,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("POSTGRES_INTEGRATION") != "1",
    reason="Тест квоты экспериментов требует PostgreSQL",
)


def test_parallel_experiment_creation_respects_active_run_quota() -> None:
    assert engine.dialect.name == "postgresql"
    suffix = uuid4().hex
    with SessionLocal() as db:
        prompt = PromptVersion(
            name=f"quota-{suffix}",
            version="v1",
            content="Analyse.",
        )
        db.add(prompt)
        db.commit()
        prompt_id = prompt.id
        baseline_active = db.scalar(
            select(func.count())
            .select_from(ExperimentRun)
            .where(ExperimentRun.status.in_(("pending", "running"))),
        )

    barrier = Barrier(2)

    def create(model: str) -> str:
        payload = ExperimentCreate.model_validate(
            {
                "name": f"quota-{model}-{suffix}",
                "prompt_version_id": prompt_id,
                "scenario": {"temperature": 90},
                "criteria": {
                    "temperature": {
                        "evaluator": "contains_all",
                        "terms": ["temperature"],
                    },
                },
                "runs": [{"provider": "ollama", "model": model}],
            },
        )
        with SessionLocal() as db:
            db.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait(timeout=5)
            try:
                create_experiment(
                    db,
                    payload,
                    max_active_runs=(baseline_active or 0) + 1,
                    max_runs_per_hour=1_000_000,
                )
            except ExperimentQuotaExceededError:
                db.rollback()
                return "quota"
            return "created"

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = [
                future.result(timeout=10)
                for future in (
                    executor.submit(create, "model-a"),
                    executor.submit(create, "model-b"),
                )
            ]

        assert sorted(outcomes) == ["created", "quota"]
        with SessionLocal() as db:
            created_runs = db.scalar(
                select(func.count())
                .select_from(ExperimentRun)
                .join(Experiment, Experiment.id == ExperimentRun.experiment_id)
                .where(Experiment.prompt_version_id == prompt_id),
            )
        assert created_runs == 1
    finally:
        with SessionLocal() as db:
            db.execute(
                delete(Experiment).where(Experiment.prompt_version_id == prompt_id),
            )
            prompt = db.get(PromptVersion, prompt_id)
            if prompt is not None:
                db.delete(prompt)
            db.commit()
