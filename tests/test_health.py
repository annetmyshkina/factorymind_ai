from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


def test_health_check_returns_ok(unauthenticated_client: TestClient) -> None:
    response = unauthenticated_client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readiness_check_returns_ready(
    unauthenticated_client: TestClient,
) -> None:
    response = unauthenticated_client.get("/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_readiness_check_returns_503_when_database_is_unavailable(
    unauthenticated_client: TestClient,
    db_session: Session,
    monkeypatch,
) -> None:
    def fail_execute(*args: object, **kwargs: object) -> None:
        raise SQLAlchemyError("sensitive database error")

    monkeypatch.setattr(db_session, "execute", fail_execute)

    response = unauthenticated_client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"detail": "База данных недоступна"}
    assert "sensitive database error" not in response.text
