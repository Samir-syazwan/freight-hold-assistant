from fastapi.testclient import TestClient

from app.main import app


def test_health_db_up():
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["database"] == "up"
    assert body["scenario_today"] == "2026-11-20"


def test_secrets_not_exposed_in_settings_repr():
    from app.config import get_settings

    s = get_settings()
    assert s.postgres_password.get_secret_value() not in repr(s)
    assert s.database_url.startswith("postgresql+psycopg://")
