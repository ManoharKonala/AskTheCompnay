"""F-028: workspace scoping, PII-redacted audit logs, admin event trail and audit retention."""
import datetime
import secrets
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.conftest import BOOTSTRAP_ADMIN_PASSWORD


def _login(client, username, password):
    res = client.post("/auth/token", data={"username": username, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _admin(client):
    return _login(client, "bootstrap_admin", BOOTSTRAP_ADMIN_PASSWORD)


def _make_workspace_admin(db_session, slug):
    """Creates a second workspace with its own admin and returns (workspace_id, username, password)."""
    from src.auth.jwt import get_password_hash
    from src.db.models import User, Workspace

    ws = Workspace(slug=slug, name=slug.title())
    db_session.add(ws)
    db_session.flush()
    password = secrets.token_urlsafe(12)
    username = f"{slug}_admin"
    db_session.add(
        User(
            username=username,
            hashed_password=get_password_hash(password),
            groups=["admin", "Public"],
            workspace_id=ws.id,
        )
    )
    db_session.commit()
    return ws.id, username, password


@pytest.fixture()
def query_mocks():
    from src.main import app, get_llm_service, get_search_service

    search = MagicMock()
    search.semantic_cache_lookup.return_value = None
    search.search.return_value = [
        {"id": 1, "filename": "p.md", "source_type": "confluence", "text": "t", "allowed_groups": ["Public"],
         "rerank_score": 2.0}
    ]
    llm = MagicMock()
    llm.agenerate_answer = AsyncMock(
        return_value=("Call John Smith at john.smith@example.com [Source: p.md]", ["p.md"])
    )
    app.dependency_overrides[get_search_service] = lambda: search
    app.dependency_overrides[get_llm_service] = lambda: llm
    yield search, llm
    app.dependency_overrides.pop(get_search_service, None)
    app.dependency_overrides.pop(get_llm_service, None)


def test_login_token_and_me_carry_the_users_workspace(client, db_session):
    from src.auth.jwt import decode_access_token
    from src.db.models import DEFAULT_WORKSPACE_ID

    _ws_id, username, password = _make_workspace_admin(db_session, "acme")
    token = _login(client, username, password)["Authorization"].split()[1]

    assert decode_access_token(token)["ws"] == "acme"
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["workspace"] == "acme"

    default_token = _admin(client)["Authorization"].split()[1]
    assert decode_access_token(default_token)["ws"] == "default"
    assert DEFAULT_WORKSPACE_ID == 1


def test_query_audit_log_is_pii_redacted_and_workspace_scoped(client, db_session, query_mocks):
    from src.db.models import DEFAULT_WORKSPACE_ID, AuditLog

    res = client.post(
        "/query", json={"query": "What did Jane Doe (jane.doe@example.com) ask?"}, headers=_admin(client)
    )
    assert res.status_code == 200

    log = db_session.query(AuditLog).one()
    assert log.workspace_id == DEFAULT_WORKSPACE_ID
    for raw in ("jane.doe@example.com", "Jane Doe", "john.smith@example.com", "John Smith"):
        assert raw not in log.query
        assert raw not in log.response
    assert "<EMAIL_ADDRESS>" in log.query


def test_search_is_called_with_the_callers_workspace(client, db_session, query_mocks):
    search, _llm = query_mocks
    ws_id, username, password = _make_workspace_admin(db_session, "acme")

    client.post("/query", json={"query": "q"}, headers=_login(client, username, password))

    assert search.search.call_args.kwargs["workspace_id"] == ws_id
    assert search.semantic_cache_lookup.call_args.kwargs["workspace_id"] == ws_id


def test_admin_logs_and_users_are_limited_to_the_admins_workspace(client, db_session, query_mocks):
    from src.db.models import AuditLog

    client.post("/query", json={"query": "default workspace question"}, headers=_admin(client))
    _ws_id, username, password = _make_workspace_admin(db_session, "acme")
    acme_headers = _login(client, username, password)

    logs = client.get("/admin/logs", headers=acme_headers).json()
    assert logs["total"] == 0 and logs["logs"] == []
    assert db_session.query(AuditLog).count() == 1

    # An admin cannot change users who belong to another workspace.
    res = client.put("/admin/users/bootstrap_admin/groups", json={"groups": ["Public"]}, headers=acme_headers)
    assert res.status_code == 404


def test_upload_and_seed_ingestion_write_admin_events(client, db_session, mock_celery):
    from src.db.models import DEFAULT_WORKSPACE_ID, AdminEvent

    headers = _admin(client)
    res = client.post(
        "/ingest/file",
        files={"file": ("notes.md", b"# Notes\nhello", "text/markdown")},
        data={"allowed_groups": "HR"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    client.post("/ingest", headers=headers)

    events = {e.action: e for e in db_session.query(AdminEvent).all()}
    upload = events["document.upload"]
    assert upload.actor == "bootstrap_admin"
    assert upload.workspace_id == DEFAULT_WORKSPACE_ID
    assert upload.target == "notes.md"
    assert upload.details["allowed_groups"] == ["HR"]
    assert upload.details["size_bytes"] == len(b"# Notes\nhello")
    assert "ingest.seed" in events


def test_ingestion_tasks_carry_the_workspace(client, db_session, mock_celery):
    ws_id, username, password = _make_workspace_admin(db_session, "acme")
    client.post(
        "/ingest/file",
        files={"file": ("a.md", b"# A", "text/markdown")},
        data={"allowed_groups": "Public"},
        headers=_login(client, username, password),
    )
    assert mock_celery.call_args.kwargs["workspace_id"] == ws_id


def test_retention_purges_only_expired_query_logs(db_session, monkeypatch):
    from config import Config
    from src.celery_app import purge_expired_audit_logs
    from src.db.models import DEFAULT_WORKSPACE_ID, AuditLog

    now = datetime.datetime.now(datetime.UTC)
    for days in (200, 91, 10):
        db_session.add(
            AuditLog(query=f"q{days}", response="r", workspace_id=DEFAULT_WORKSPACE_ID,
                     timestamp=now - datetime.timedelta(days=days))
        )
    db_session.commit()

    monkeypatch.setattr(Config, "AUDIT_RETENTION_DAYS", 90)
    assert purge_expired_audit_logs() == 2
    assert [log.query for log in db_session.query(AuditLog).all()] == ["q10"]

    monkeypatch.setattr(Config, "AUDIT_RETENTION_DAYS", 0)
    db_session.add(AuditLog(query="old", response="r", workspace_id=DEFAULT_WORKSPACE_ID,
                            timestamp=now - datetime.timedelta(days=4000)))
    db_session.commit()
    assert purge_expired_audit_logs() == 0
    assert db_session.query(AuditLog).count() == 2


def test_retention_runs_daily_from_celery_beat():
    from src.celery_app import celery_app

    schedule = celery_app.conf.beat_schedule
    assert any(entry["task"] == "purge_expired_audit_logs" for entry in schedule.values())


def test_qdrant_search_filter_requires_the_workspace():
    from src.retrieval.search import build_acl_filter

    flt = build_acl_filter(["HR"], workspace_id=7)
    conditions = {c.key: c.match for c in flt.must}
    assert conditions["workspace_id"].value == 7
    assert set(conditions["allowed_groups"].any) == {"HR", "Public"}
    assert conditions["is_active"].value is True


def test_semantic_cache_never_serves_another_workspace(monkeypatch):
    from src.retrieval.search import SearchService

    service = SearchService.__new__(SearchService)
    service.redisvl_index = MagicMock()
    service.VectorQuery = MagicMock()
    service.pipeline = MagicMock()
    service.pipeline.model.encode.return_value = {"dense_vecs": [[0.0] * 4]}
    service.redisvl_index.query.return_value = [
        {"query_text": "q", "response_text": "other", "allowed_groups": "Public",
         "workspace_id": "2", "vector_distance": "0.01"},
        {"query_text": "q", "response_text": "legacy entry", "allowed_groups": "Public", "vector_distance": "0.01"},
    ]

    assert service.semantic_cache_lookup("q", ["Public"], workspace_id=1) is None
    service.redisvl_index.query.return_value.append(
        {"query_text": "q", "response_text": "mine", "allowed_groups": "Public",
         "workspace_id": "1", "vector_distance": "0.02"}
    )
    assert service.semantic_cache_lookup("q", ["Public"], workspace_id=1) == "mine"


def test_lsh_dedup_keys_are_scoped_to_the_workspace():
    from src.ingestion.pipeline import lsh_key, lsh_key_in_workspace

    key = lsh_key(3, "confluence", "a.md", 2, 0)
    assert lsh_key_in_workspace(key, 3)
    assert not lsh_key_in_workspace(key, 1)
    # Keys written before workspaces existed belong to the default workspace.
    assert lsh_key_in_workspace("confluence:a.md:v1:0", 1)
    assert not lsh_key_in_workspace("confluence:a.md:v1:0", 3)


def test_migration_moves_existing_rows_into_the_default_workspace(tmp_path, project_root):
    import os

    import sqlalchemy as sa
    from alembic import command
    from alembic.config import Config as AlembicConfig

    db_path = tmp_path / "tenancy.db"
    url = f"sqlite:///{db_path}"
    cfg = AlembicConfig(os.path.join(project_root, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(project_root, "alembic"))
    engine = sa.create_engine(url)
    try:
        with engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, "0001_initial_schema")
            conn.execute(sa.text(
                "INSERT INTO users (id, username, hashed_password, groups) VALUES (5, 'old', 'x', '[\"Public\"]')"
            ))
            conn.execute(sa.text(
                "INSERT INTO audit_logs (id, user_id, query, response) VALUES (9, 5, 'q', 'r')"
            ))
            command.upgrade(cfg, "head")
            assert conn.execute(sa.text("SELECT id, slug FROM workspaces")).all() == [(1, "default")]
            assert conn.execute(sa.text("SELECT workspace_id FROM users WHERE id = 5")).scalar() == 1
            assert conn.execute(sa.text("SELECT workspace_id FROM audit_logs WHERE id = 9")).scalar() == 1
            assert "admin_events" in sa.inspect(conn).get_table_names()
    finally:
        engine.dispose()


def test_admin_events_endpoint_lists_only_the_callers_workspace(client, db_session, mock_celery):
    headers = _admin(client)
    client.post(
        "/ingest/file",
        files={"file": ("n.md", b"# N", "text/markdown")},
        data={"allowed_groups": "Public"},
        headers=headers,
    )
    events = client.get("/admin/events", headers=headers).json()
    assert events["total"] == 1
    assert events["events"][0]["action"] == "document.upload"
    assert events["events"][0]["actor"] == "bootstrap_admin"

    _ws_id, username, password = _make_workspace_admin(db_session, "acme")
    other = client.get("/admin/events", headers=_login(client, username, password)).json()
    assert other == {"total": 0, "skip": 0, "limit": 50, "events": []}

    client.post("/auth/register", json={"username": "plain", "password": "pw"}, headers=headers)
    plain = _login(client, "plain", "pw")
    assert client.get("/admin/events", headers=plain).status_code == 403
