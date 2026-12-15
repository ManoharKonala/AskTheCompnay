import os
import secrets
import sys
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

# The real name model is a large download; .github/workflows/privacy.yml tests it. Set before config.py is imported.
os.environ["PII_NAME_MODEL"] = "spacy"

# Test-only credentials, generated per run so no secret-shaped literal is committed.
BOOTSTRAP_ADMIN_PASSWORD = secrets.token_urlsafe(16)


# Ensure project root is in path
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# Setup shared in-memory SQLite with StaticPool so all connections and threads share the same database
SQLALCHEMY_DATABASE_URL = "sqlite://"

engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(scope="session")
def project_root():
    return PROJECT_ROOT


@pytest.fixture(autouse=True)
def init_test_db(monkeypatch):
    """Bind app DB engine/SessionLocal to in-memory SQLite and reset tables per test."""
    import src.db.connection as db_conn
    from config import Config
    from src.db.models import Base

    monkeypatch.setattr(db_conn, "engine", engine)
    monkeypatch.setattr(db_conn, "SessionLocal", TestingSessionLocal)
    monkeypatch.setattr(Config, "BOOTSTRAP_ADMIN_USER", "bootstrap_admin")
    monkeypatch.setattr(Config, "BOOTSTRAP_ADMIN_PASSWORD", BOOTSTRAP_ADMIN_PASSWORD)
    monkeypatch.setattr(Config, "JWT_SECRET", secrets.token_urlsafe(32))
    monkeypatch.setattr(Config, "POSTGRES_PASSWORD", secrets.token_urlsafe(16))
    monkeypatch.setattr(Config, "MINIO_ACCESS_KEY", secrets.token_urlsafe(16))
    monkeypatch.setattr(Config, "MINIO_SECRET_KEY", secrets.token_urlsafe(24))
    monkeypatch.setattr(Config, "QDRANT_API_KEY", secrets.token_urlsafe(24))
    monkeypatch.setattr(Config, "REDIS_URL", f"redis://:{secrets.token_hex(16)}@localhost:6379")

    Base.metadata.create_all(bind=engine)
    from src.db.models import DEFAULT_WORKSPACE_ID, Workspace

    with TestingSessionLocal() as seed:
        seed.add(Workspace(id=DEFAULT_WORKSPACE_ID, slug="default", name="Default workspace"))
        seed.commit()
    yield
    Base.metadata.drop_all(bind=engine)


@pytest.fixture()
def db_session(init_test_db):
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture()
def client(db_session, monkeypatch):
    from src.db.connection import get_db
    from src.main import app

    monkeypatch.setattr("src.main.init_dbs", lambda: None)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app, base_url="https://testserver") as c:
        yield c
    app.dependency_overrides.clear()


# ==========================================
# External Service Mocks & Test Overrides
# ==========================================

@pytest.fixture(autouse=True)
def disable_rate_limiter(request):
    """Disable slowapi rate limits during testing to prevent 429 errors."""
    if "client" not in request.fixturenames:
        yield
        return
    from src.main import limiter

    if hasattr(limiter, "enabled"):
        original_state = limiter.enabled
        limiter.enabled = False
        yield
        limiter.enabled = original_state
    else:
        yield


@pytest.fixture(autouse=True)
def mock_qdrant():
    """Prevent tests from attempting to connect to Qdrant."""
    with patch("src.db.connection.qdrant_client") as m:
        yield m


@pytest.fixture(autouse=True)
def mock_redis():
    """Prevent tests from attempting to connect to Redis."""
    try:
        with patch("redis.Redis.from_url") as r, patch("redisvl.index.SearchIndex", create=True):
            yield r
    except Exception:
        yield None


@pytest.fixture(autouse=True)
def mock_minio(request):
    """Prevent tests from attempting to connect to MinIO."""
    if "client" not in request.fixturenames:
        yield None
        return
    with patch("src.main.minio_client") as m:
        yield m


@pytest.fixture(autouse=True)
def mock_celery(request):
    """Prevent tests from dispatching real Celery tasks."""
    if "client" not in request.fixturenames:
        yield None
        return
    with patch("src.main.ingest_file_task.delay") as m:
        yield m

class MockFixture:
    def __init__(self):
        self._patches = []

    def patch(self, *args, **kwargs):
        p = patch(*args, **kwargs)
        mock_obj = p.start()
        self._patches.append(p)
        return mock_obj

    def MagicMock(self, *args, **kwargs):
        return MagicMock(*args, **kwargs)

    def stopall(self):
        for p in reversed(self._patches):
            try:
                p.stop()
            except Exception:
                pass

@pytest.fixture
def mocker():
    """Universal mocker fixture based on standard unittest.mock."""
    m = MockFixture()
    try:
        yield m
    finally:
        m.stopall()
