"""
Test setup: use a throwaway SQLite file and run Celery tasks inline,
so tests need no Postgres or Redis.
"""
import os

os.environ["DATABASE_URL"] = "sqlite:///./test.db"
os.environ["CELERY_EAGER"] = "1"
os.environ["SEND_JITTER_SECONDS"] = "0"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, engine  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    """Every test starts with empty tables."""
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def user(client):
    """Priya from the design doc."""
    r = client.post("/v1/users", json={"name": "Priya", "phone": "+919876543210", "timezone": "Asia/Kolkata"})
    assert r.status_code == 201
    return r.json()


@pytest.fixture
def auth(user):
    return {"X-User-Id": str(user["id"])}
