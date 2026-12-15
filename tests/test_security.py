"""F-047 to F-052: open databases, unnamed audit rows, late access removal, files replaced by name, plain HTTP."""
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from config import Config, with_password
from tests.conftest import BOOTSTRAP_ADMIN_PASSWORD

ROOT = Path(__file__).parents[1]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))


def login(client, username, password):
    res = client.post("/auth/token", data={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def admin(client):
    return login(client, "bootstrap_admin", BOOTSTRAP_ADMIN_PASSWORD)


def add_user(db, name, groups):
    from src.auth.jwt import get_password_hash
    from src.db.models import User

    db.add(User(username=name, hashed_password=get_password_hash("pw"), groups=groups))
    db.commit()


# ---- F-047: databases ----

def test_only_caddy_is_published_to_other_machines():
    """Docker opens published ports past the firewall, and Qdrant alone would show every chunk."""
    open_to_all = {name for name, service in COMPOSE["services"].items()
                   for port in service.get("ports", []) if not port.startswith("127.0.0.1:")}

    assert open_to_all <= {"caddy"}


def test_databases_do_not_start_without_a_password():
    qdrant, redis = COMPOSE["services"]["qdrant"], COMPOSE["services"]["redis"]

    assert qdrant["environment"]["QDRANT__SERVICE__API_KEY"].startswith("${QDRANT_API_KEY:?")
    assert redis["environment"]["REDISCLI_AUTH"].startswith("${REDIS_PASSWORD:?")
    assert "--requirepass" in redis["command"]


@pytest.mark.parametrize("url, password, expected", [
    ("redis://redis:6379", "a/b@c", "redis://:a%2Fb%40c@redis:6379"),
    ("redis://redis:6379/2", "", "redis://redis:6379/2"),
    ("redis://:own@redis:6379", "other", "redis://:own@redis:6379"),
])
def test_redis_password_is_added_to_the_url(url, password, expected):
    assert with_password(url, password) == expected


@pytest.fixture
def production(monkeypatch):
    for name, value in {
        "APP_ENV": "production", "JWT_SECRET": "j" * 32, "POSTGRES_PASSWORD": "p" * 20, "MINIO_ACCESS_KEY": "m" * 20,
        "MINIO_SECRET_KEY": "s" * 20, "QDRANT_API_KEY": "q" * 20, "REDIS_URL": "redis://:rrrrrrrr@redis:6379",
        "BOOTSTRAP_ADMIN_USER": "root", "BOOTSTRAP_ADMIN_PASSWORD": "b" * 20, "COOKIE_SECURE": True,
    }.items():
        monkeypatch.setattr(Config, name, value)


def test_production_starts_with_every_secret_set(production):
    Config.validate_runtime_secrets()


@pytest.mark.parametrize("name, value, error", [
    ("QDRANT_API_KEY", "", "QDRANT_API_KEY"),
    ("REDIS_URL", "redis://redis:6379", "REDIS_PASSWORD"),
])
def test_production_refuses_to_start_without_database_passwords(production, monkeypatch, name, value, error):
    monkeypatch.setattr(Config, name, value)
    with pytest.raises(RuntimeError, match=error):
        Config.validate_runtime_secrets()


def test_every_secret_that_compose_requires_is_in_the_example():
    required = set(re.findall(r"\$\{(\w+):\?", (ROOT / "docker-compose.yml").read_text(encoding="utf-8")))
    example = {line.partition("=")[0] for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()}

    assert required <= example


# ---- F-048: who asked ----

@pytest.fixture
def answers():
    from src.main import app, get_llm_service, get_search_service

    async def answer(*_):
        return "Yes [Source: p.md]", ["p.md"]

    search, llm = MagicMock(), MagicMock(agenerate_answer=answer)
    search.semantic_cache_lookup.return_value = None
    search.search.return_value = [{"id": 1, "filename": "p.md", "source_type": "confluence", "text": "t",
                                   "allowed_groups": ["Public"], "rerank_score": 2.0}]
    app.dependency_overrides |= {get_search_service: lambda: search, get_llm_service: lambda: llm}
    yield search
    app.dependency_overrides.clear()


@pytest.mark.parametrize("cached", [None, "From the cache"])
def test_questions_of_sso_users_are_logged_with_their_name(client, db_session, answers, monkeypatch, cached):
    from src.db.models import AuditLog

    add_user(db_session, "maria", ["HR"])  # a built-in account that happens to have the same name
    answers.semantic_cache_lookup.return_value = cached
    monkeypatch.setattr(Config, "AUTH_MODE", "oidc")
    monkeypatch.setattr("src.main.verify_oidc_token", lambda token: {"sub": "maria", "groups": ["Public"]})

    assert client.post("/query", json={"query": "q"}, headers={"Authorization": "Bearer x"}).status_code == 200

    log = db_session.query(AuditLog).one()
    assert (log.username, log.user_id) == ("maria", None)


def test_admins_see_who_asked(client, answers):
    headers = admin(client)
    client.post("/query", json={"query": "q"}, headers=headers)

    log = client.get("/admin/logs", headers=headers).json()["logs"][0]
    assert log["username"] == "bootstrap_admin" and log["user_id"] is not None


def test_migration_names_the_existing_rows(tmp_path):
    from alembic import command
    from alembic.config import Config as AlembicConfig
    from sqlalchemy import create_engine, text

    engine = create_engine(f"sqlite:///{tmp_path / 'm.db'}")
    settings = AlembicConfig(str(ROOT / "alembic.ini"))
    settings.set_main_option("script_location", str(ROOT / "alembic"))

    def migrate(step, target):
        with engine.begin() as connection:
            settings.attributes["connection"] = connection
            step(settings, target)

    migrate(command.upgrade, "0002_workspaces_and_admin_events")
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO users (id, username, hashed_password, groups, workspace_id) "
                                "VALUES (7, 'ana', 'x', '[]', 1)"))
        connection.execute(text("INSERT INTO audit_logs (user_id, workspace_id, query, response) "
                                "VALUES (7, 1, 'local', 'r'), (NULL, 1, 'sso', 'r')"))
    migrate(command.upgrade, "head")
    with engine.begin() as connection:
        rows = dict(connection.execute(text("SELECT query, username FROM audit_logs")).fetchall())
    assert rows == {"local": "ana", "sso": None}
    migrate(command.downgrade, "0002_workspaces_and_admin_events")
    migrate(command.upgrade, "head")
    engine.dispose()


# ---- F-049: access removed while logged in ----

def test_a_removed_group_counts_from_the_next_request(client, db_session, answers):
    add_user(db_session, "ben", ["HR", "Public"])
    ben = login(client, "ben", "pw")
    client.post("/query", json={"query": "q"}, headers=ben)
    assert answers.search.call_args.args[1] == ["HR", "Public"]

    res = client.put("/admin/users/ben/groups", json={"groups": ["Public"]}, headers=admin(client))
    assert res.status_code == 200
    client.post("/query", json={"query": "q"}, headers=ben)

    assert answers.search.call_args.args[1] == ["Public"]
    assert answers.semantic_cache_lookup.call_args.args[1] == ["Public"], "nor answers cached for HR"


def test_a_former_admin_and_a_deleted_account_are_locked_out(client, db_session):
    from src.db.models import User

    add_user(db_session, "eve", ["admin"])
    eve = login(client, "eve", "pw")
    assert client.get("/admin/logs", headers=eve).status_code == 200

    db_session.query(User).filter(User.username == "eve").update({"groups": ["Public"]})
    db_session.commit()
    assert client.get("/admin/logs", headers=eve).status_code == 403

    db_session.query(User).filter(User.username == "eve").delete()
    db_session.commit()
    assert client.get("/auth/me", headers=eve).status_code == 401


# ---- F-050: files with the same name ----

def add_document(db, name="policy.md", groups=("HR",), source_type="confluence"):
    from src.db.models import Document, DocumentChunk

    doc = Document(filename=name, source_type=source_type, filepath="x", version=1, is_active=1)
    doc.chunks = [DocumentChunk(chunk_index=0, text_content="t", allowed_groups=list(groups))]
    db.add(doc)
    db.commit()


def upload(client, headers, groups, **data):
    return client.post("/ingest/file", headers=headers, files={"file": ("policy.md", b"# P", "text/markdown")},
                       data={"allowed_groups": groups, **data})


def test_a_file_of_other_groups_is_only_replaced_on_request(client, db_session, mock_celery):
    from src.db.models import AdminEvent

    add_document(db_session)
    headers = admin(client)

    refused = upload(client, headers, "Finance")
    assert refused.status_code == 409 and "policy.md already exists" in refused.json()["detail"]
    assert "HR" not in refused.json()["detail"]
    assert not mock_celery.called

    assert upload(client, headers, "Finance", replace="true").status_code == 200
    assert mock_celery.call_args.kwargs["replace"] is True
    event = db_session.query(AdminEvent).filter(AdminEvent.action == "document.upload").one()
    assert (event.details["replaced_groups"], event.details["allowed_groups"]) == (["HR"], ["Finance"])


def test_a_new_version_for_the_same_groups_needs_no_confirmation(client, db_session, mock_celery):
    add_document(db_session, groups=("HR", "Finance"))

    assert upload(client, admin(client), "Finance,HR").status_code == 200


def test_nobody_replaces_a_file_they_cannot_read(client, db_session, mock_celery):
    add_document(db_session)
    add_user(db_session, "fin", ["Finance", "ingestor"])
    add_user(db_session, "hr", ["HR", "ingestor"])

    assert upload(client, login(client, "fin", "pw"), "Finance", replace="true").status_code == 403
    assert not mock_celery.called
    assert upload(client, login(client, "hr", "pw"), "HR,Finance", replace="true").status_code == 200


def test_the_worker_refuses_too_and_does_not_try_again(db_session, tmp_path, monkeypatch):
    """Two uploads of the same name can pass the API's check before either of them is stored."""
    import src.celery_app as tasks
    from src.db.models import Document, FailedIngestion
    from src.ingestion.pipeline import IngestionPipeline

    add_document(db_session)
    path = tmp_path / "policy.md"
    path.write_text("# P\ntext", encoding="utf-8")
    pipeline = IngestionPipeline.__new__(IngestionPipeline)
    pipeline.parsers = {}
    monkeypatch.setattr(tasks, "_pipeline", pipeline)

    result = tasks.ingest_file_task.apply(args=[str(path), "confluence", ["Finance"]])

    assert result.status == "FAILURE" and "not replaced" in str(result.result)
    failed = db_session.query(FailedIngestion).one()
    assert (failed.retry_count, failed.allowed_groups) == (0, ["Finance"])
    assert db_session.query(Document).filter(Document.is_active == 1).count() == 1


# ---- F-051: HTTPS ----

def test_caddy_serves_https_hides_the_metrics_and_passes_real_addresses():
    caddyfile = (ROOT / "Caddyfile").read_text(encoding="utf-8")

    assert "443:443" in COMPOSE["services"]["caddy"]["ports"]
    assert "respond /api/metrics 404" in caddyfile and "Strict-Transport-Security" in caddyfile
    assert "--proxy-headers" in COMPOSE["services"]["api"]["command"], "or all users share one rate limit"


@pytest.mark.parametrize("name, value, error", [
    ("QDRANT_API_KEY", "<your_qdrant_api_key>", "QDRANT_API_KEY"),
    ("REDIS_URL", "redis://:%3Cyour_redis_password%3E@redis:6379", "REDIS_PASSWORD"),
    ("JWT_SECRET", "<your_jwt_secret>", "JWT_SECRET"),
    ("COOKIE_SECURE", False, "COOKIE_SECURE"),
])
def test_production_refuses_placeholders_and_insecure_cookies(production, monkeypatch, name, value, error):
    monkeypatch.setattr(Config, name, value)
    with pytest.raises(RuntimeError, match=error):
        Config.validate_runtime_secrets()


# ---- F-052: images ----

def test_secrets_are_kept_out_of_the_images():
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()

    assert {".env", ".env.*", "certs/"} <= set(ignored)
