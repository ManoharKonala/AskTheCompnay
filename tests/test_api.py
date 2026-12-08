from unittest.mock import AsyncMock, MagicMock, patch

from tests.conftest import BOOTSTRAP_ADMIN_PASSWORD


def _bootstrap_admin_headers(client):
    token = client.post(
        "/auth/token",
        data={"username": "bootstrap_admin", "password": BOOTSTRAP_ADMIN_PASSWORD},
    ).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_register_and_login(client):
    admin_headers = _bootstrap_admin_headers(client)

    # 1. Register as bootstrap admin in production mode
    res = client.post(
        "/auth/register",
        json={"username": "testuser", "password": "testpassword"},
        headers=admin_headers,
    )
    assert res.status_code == 201
    assert res.json() == {"message": "User registered successfully"}

    # 2. Duplicate registration should fail
    res_dup = client.post(
        "/auth/register",
        json={"username": "testuser", "password": "testpassword"},
        headers=admin_headers,
    )
    assert res_dup.status_code == 400

    # 3. Login returns token with minimum Public group
    login_res = client.post(
        "/auth/token",
        data={"username": "testuser", "password": "testpassword"},
    )
    assert login_res.status_code == 200
    assert "access_token" in login_res.json()
    assert login_res.json()["groups"] == ["Public"]


def test_admin_logs_rbac(client):
    admin_headers = _bootstrap_admin_headers(client)

    # Register non-admin
    client.post(
        "/auth/register",
        json={"username": "guest", "password": "guestpassword"},
        headers=admin_headers,
    )
    token = client.post(
        "/auth/token",
        data={"username": "guest", "password": "guestpassword"},
    ).json()["access_token"]

    # Non-admin access should be forbidden
    res = client.get("/admin/logs", headers={"Authorization": f"Bearer {token}"})
    assert res.status_code == 403

    # Admin access should succeed
    res_admin = client.get("/admin/logs", headers=admin_headers)
    assert res_admin.status_code == 200
    assert isinstance(res_admin.json(), dict)


def test_ingest_endpoint(client):
    admin_headers = _bootstrap_admin_headers(client)

    with patch("src.main.ingest_file_task.delay") as mock_celery:
        res = client.post("/ingest", headers=admin_headers)
        assert res.status_code == 200
        assert "Dispatched" in res.json()["message"]
        assert mock_celery.called


def test_query_endpoint(client):
    from src.main import app, get_llm_service, get_search_service

    mock_search = MagicMock()
    mock_search.semantic_cache_lookup.return_value = None
    mock_search.search.return_value = [
        {"id": 1, "text": "foo", "filename": "bar", "source_type": "pdf", "allowed_groups": ["Public"]}
    ]

    mock_llm = MagicMock()
    mock_llm.agenerate_answer = AsyncMock(return_value=("Hello World", ["bar"]))

    app.dependency_overrides[get_search_service] = lambda: mock_search
    app.dependency_overrides[get_llm_service] = lambda: mock_llm

    try:
        admin_headers = _bootstrap_admin_headers(client)
        client.post(
            "/auth/register",
            json={"username": "asker", "password": "pw"},
            headers=admin_headers,
        )
        token = client.post("/auth/token", data={"username": "asker", "password": "pw"}).json()["access_token"]

        res = client.post("/query", json={"query": "hello?"}, headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200
        data = res.json()
        assert data["answer"] == "Hello World"
        assert data["citations"] == ["bar"]
        assert data["cached"] is False
    finally:
        app.dependency_overrides.pop(get_search_service, None)
        app.dependency_overrides.pop(get_llm_service, None)


def test_dlq_endpoints(client, db_session, mock_celery):
    from src.db.models import FailedIngestion

    admin_headers = _bootstrap_admin_headers(client)

    failed_task = FailedIngestion(
        filepath="minio://documents/bad.pdf",
        source_type="pdf",
        allowed_groups=["Public"],
        error_message="Corrupted header",
        retry_count=3,
        status="FAILED",
    )
    db_session.add(failed_task)
    db_session.commit()

    # 1. Fetch DLQ
    res = client.get("/admin/dlq", headers=admin_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["total"] >= 1
    assert data["records"][0]["error_message"] == "Corrupted header"

    # 2. Retry DLQ Task
    rec_id = data["records"][0]["id"]
    retry_res = client.post(f"/admin/dlq/{rec_id}/retry", headers=admin_headers)
    assert retry_res.status_code == 200
    assert retry_res.json()["status"] == "success"
    assert mock_celery.called


def test_upload_file_endpoint(client, mock_celery):
    admin_headers = _bootstrap_admin_headers(client)

    files = {"file": ("test_doc.md", b"# Sample Confluence Content", "text/markdown")}
    res = client.post(
        "/ingest/file",
        headers=admin_headers,
        files=files,
        data={"allowed_groups": "Public"},
    )
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_celery.called


def test_query_does_not_cache_empty_or_refused(client):
    from src.main import app, get_llm_service, get_search_service

    mock_search = MagicMock()
    mock_search.semantic_cache_lookup.return_value = None
    mock_search.search.return_value = []

    mock_llm = MagicMock()
    mock_llm.agenerate_answer = AsyncMock(return_value=("I could not find any relevant information.", []))

    app.dependency_overrides[get_search_service] = lambda: mock_search
    app.dependency_overrides[get_llm_service] = lambda: mock_llm

    try:
        admin_headers = _bootstrap_admin_headers(client)
        client.post(
            "/auth/register",
            json={"username": "asker2", "password": "pw"},
            headers=admin_headers,
        )
        token = client.post("/auth/token", data={"username": "asker2", "password": "pw"}).json()["access_token"]
        res = client.post("/query", json={"query": "unknown?"}, headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 200
        assert not mock_search.semantic_cache_set.called
    finally:
        app.dependency_overrides.pop(get_search_service, None)
        app.dependency_overrides.pop(get_llm_service, None)


def test_admin_endpoints_reject_non_admin(client, db_session):
    from src.db.models import FailedIngestion

    admin_headers = _bootstrap_admin_headers(client)
    client.post(
        "/auth/register",
        json={"username": "regular_user", "password": "pw"},
        headers=admin_headers,
    )
    token = client.post("/auth/token", data={"username": "regular_user", "password": "pw"}).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}

    failed = FailedIngestion(
        filepath="minio://documents/bad.pdf",
        source_type="pdf",
        error_message="err",
        retry_count=3,
        status="FAILED",
    )
    db_session.add(failed)
    db_session.commit()
    db_session.refresh(failed)

    assert client.get("/admin/logs", headers=headers).status_code == 403
    assert client.get("/admin/dlq", headers=headers).status_code == 403
    assert client.post(f"/admin/dlq/{failed.id}/retry", headers=headers).status_code == 403
    response = client.put("/admin/users/regular_user/groups", json={"groups": ["admin"]}, headers=headers)
    assert response.status_code == 403


def test_oidc_rejects_forged_unsigned_admin_token(client, monkeypatch):
    import base64
    import json

    import src.auth.oidc as oidc_mod
    from config import Config

    def _b64u(data: dict) -> str:
        raw = json.dumps(data).encode("utf-8")
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    forged_token = (
        _b64u({"alg": "none", "typ": "JWT"})
        + "."
        + _b64u({"sub": "attacker", "groups": ["admin"], "iss": "https://evil.example"})
        + "."
    )

    monkeypatch.setattr(Config, "AUTH_MODE", "oidc")
    monkeypatch.setattr(Config, "OIDC_ISSUER_URL", "")
    monkeypatch.setattr(oidc_mod, "_jwks_client", None)

    res = client.get("/admin/logs", headers={"Authorization": f"Bearer {forged_token}"})
    assert res.status_code == 401

    # Also fail closed when issuer IS configured but JWKS lookup fails
    monkeypatch.setattr(Config, "OIDC_ISSUER_URL", "https://idp.example.com/realms/prod")
    monkeypatch.setattr(Config, "OIDC_AUDIENCE", "askthecompany-app")
    res2 = client.get("/admin/logs", headers={"Authorization": f"Bearer {forged_token}"})
    assert res2.status_code == 401


def test_oidc_verifies_signature_issuer_and_audience(client, monkeypatch):
    import datetime

    import jwt as pyjwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    import src.auth.oidc as oidc_mod
    from config import Config

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()

    class _FakeSigningKey:
        key = public_key

    class _FakeJWKS:
        def get_signing_key_from_jwt(self, token):
            return _FakeSigningKey()

    monkeypatch.setattr(Config, "AUTH_MODE", "oidc")
    monkeypatch.setattr(Config, "OIDC_ISSUER_URL", "https://idp.example.com/realms/prod")
    monkeypatch.setattr(Config, "OIDC_AUDIENCE", "askthecompany-app")
    monkeypatch.setattr(oidc_mod, "get_jwks_client", lambda: _FakeJWKS())

    now = datetime.datetime.now(datetime.UTC)
    valid_token = pyjwt.encode(
        {
            "sub": "alice",
            "groups": ["admin"],
            "iss": "https://idp.example.com/realms/prod",
            "aud": "askthecompany-app",
            "exp": now + datetime.timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
    )
    wrong_iss_token = pyjwt.encode(
        {
            "sub": "alice",
            "groups": ["admin"],
            "iss": "https://evil.example.com",
            "aud": "askthecompany-app",
            "exp": now + datetime.timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
    )
    wrong_aud_token = pyjwt.encode(
        {
            "sub": "alice",
            "groups": ["admin"],
            "iss": "https://idp.example.com/realms/prod",
            "aud": "other-app",
            "exp": now + datetime.timedelta(minutes=5),
        },
        private_key,
        algorithm="RS256",
    )

    assert client.get("/admin/logs", headers={"Authorization": f"Bearer {wrong_iss_token}"}).status_code == 401
    assert client.get("/admin/logs", headers={"Authorization": f"Bearer {wrong_aud_token}"}).status_code == 401
    assert client.get("/admin/logs", headers={"Authorization": f"Bearer {valid_token}"}).status_code == 200


def test_f004_registration_restricted_and_no_role_escalation(client, monkeypatch):
    import pytest

    from config import Config
    from src.main import seed_bootstrap_admin

    monkeypatch.setattr(Config, "APP_ENV", "production")
    # Unauthenticated registration must be rejected in production
    res_unauth = client.post("/auth/register", json={"username": "attacker", "password": "pw"})
    assert res_unauth.status_code == 401

    # Missing bootstrap admin in production must fail startup
    monkeypatch.setattr(Config, "BOOTSTRAP_ADMIN_PASSWORD", "")
    with pytest.raises(RuntimeError):
        seed_bootstrap_admin()

    # Passing groups/role in registration payload must be rejected even in dev mode
    monkeypatch.setattr(Config, "APP_ENV", "dev")
    res_esc = client.post(
        "/auth/register",
        json={"username": "attacker2", "password": "pw", "groups": ["admin"]},
    )
    assert res_esc.status_code == 422


def test_f004_ingest_requires_admin_or_ingestor_and_caps_size_and_sanitizes(
    client, db_session, monkeypatch, mock_celery
):
    from config import Config
    from src.db.models import User

    monkeypatch.setattr(Config, "APP_ENV", "dev")
    client.post("/auth/register", json={"username": "public_user", "password": "pw"})
    pub_token = client.post("/auth/token", data={"username": "public_user", "password": "pw"}).json()["access_token"]

    # Public user must get 403 on /ingest and /ingest/file
    assert client.post("/ingest", headers={"Authorization": f"Bearer {pub_token}"}).status_code == 403
    files = {"file": ("../../etc/evil.md", b"# test", "text/markdown")}
    assert (
        client.post("/ingest/file", headers={"Authorization": f"Bearer {pub_token}"}, files=files).status_code == 403
    )

    # Elevate to ingestor and check filename sanitization + upload size cap
    u = db_session.query(User).filter(User.username == "public_user").first()
    u.groups = ["ingestor"]
    db_session.commit()
    ing_token = client.post("/auth/token", data={"username": "public_user", "password": "pw"}).json()["access_token"]

    res_ok = client.post(
        "/ingest/file",
        headers={"Authorization": f"Bearer {ing_token}"},
        files=files,
        data={"allowed_groups": "Engineering"},
    )
    assert res_ok.status_code == 200
    dispatched_uri = mock_celery.call_args[0][0]
    assert ".." not in dispatched_uri
    assert dispatched_uri.endswith("_evil.md")

    monkeypatch.setattr(Config, "MAX_UPLOAD_BYTES", 10)
    big_files = {"file": ("big.md", b"0123456789abcdef", "text/markdown")}
    res_big = client.post(
        "/ingest/file",
        headers={"Authorization": f"Bearer {ing_token}"},
        files=big_files,
        data={"allowed_groups": "Engineering"},
    )
    assert res_big.status_code == 413


def test_f005_upload_requires_valid_explicit_allowed_groups(client, mock_celery):
    admin_headers = _bootstrap_admin_headers(client)
    files = {"file": ("salary_sheet.md", b"# Compensation", "text/markdown")}

    # Missing allowed_groups -> 400
    assert client.post("/ingest/file", headers=admin_headers, files=files).status_code == 400
    # Empty allowed_groups -> 400
    assert (
        client.post(
            "/ingest/file", headers=admin_headers, files=files, data={"allowed_groups": " , "}
        ).status_code
        == 400
    )
    # Unknown group -> 400
    assert (
        client.post(
            "/ingest/file", headers=admin_headers, files=files, data={"allowed_groups": "BogusGroup"}
        ).status_code
        == 400
    )
    # Explicit valid group -> 200 and forwarded to Celery
    res_ok = client.post(
        "/ingest/file", headers=admin_headers, files=files, data={"allowed_groups": "HR,Management"}
    )
    assert res_ok.status_code == 200
    assert mock_celery.call_args[0][2] == ["HR", "Management"]


def test_f013_refuses_default_or_missing_secrets_in_production(monkeypatch):
    import pytest

    from config import Config

    monkeypatch.setattr(Config, "APP_ENV", "production")
    monkeypatch.setattr(Config, "JWT_SECRET", "super_secret_key_change_me_in_production")
    with pytest.raises(RuntimeError):
        Config.validate_runtime_secrets()

    monkeypatch.setattr(Config, "JWT_SECRET", "a_real_random_secret_value_for_tests_32chars")
    monkeypatch.setattr(Config, "POSTGRES_PASSWORD", "your_secure_password")
    with pytest.raises(RuntimeError):
        Config.validate_runtime_secrets()

    monkeypatch.setattr(Config, "POSTGRES_PASSWORD", "StrongPgPass!23")
    monkeypatch.setattr(Config, "MINIO_ACCESS_KEY", "minioadmin")
    monkeypatch.setattr(Config, "MINIO_SECRET_KEY", "minioadmin")
    with pytest.raises(RuntimeError):
        Config.validate_runtime_secrets()


def test_f014_cookie_auth_csrf_guard_and_logout(client):
    # Login sets HttpOnly cookie and keeps Bearer response
    login_res = client.post(
        "/auth/token",
        data={"username": "bootstrap_admin", "password": BOOTSTRAP_ADMIN_PASSWORD},
    )
    assert login_res.status_code == 200
    set_cookie = login_res.headers.get("set-cookie", "")
    assert "HttpOnly" in set_cookie
    assert "SameSite=lax" in set_cookie or "samesite=lax" in set_cookie.lower()

    # Cookie works on GET without Authorization header
    assert client.get("/auth/me").status_code == 200
    assert client.get("/admin/logs").status_code == 200

    # Cookie-authenticated mutating request WITHOUT CSRF custom header must be blocked (403)
    res_no_csrf = client.put("/admin/users/bootstrap_admin/groups", json={"groups": ["admin", "Public"]})
    assert res_no_csrf.status_code == 403

    # Cookie-authenticated mutating request WITH custom CSRF header succeeds
    res_with_csrf = client.put(
        "/admin/users/bootstrap_admin/groups",
        json={"groups": ["admin", "Public"]},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    assert res_with_csrf.status_code == 200

    # Logout clears cookie
    logout_res = client.post("/auth/logout", headers={"X-Requested-With": "XMLHttpRequest"})
    assert logout_res.status_code == 200
    assert client.get("/auth/me").status_code == 401


def test_f014_frontend_has_no_hardcoded_demo_passwords_or_localstorage_token(project_root):
    import os

    login_path = os.path.join(project_root, "frontend", "src", "app", "login", "page.tsx")
    api_path = os.path.join(project_root, "frontend", "src", "lib", "api.ts")
    with open(login_path, encoding="utf-8") as f:
        login_src = f.read()
    with open(api_path, encoding="utf-8") as f:
        api_src = f.read()

    for secret in ("guest123", "hr123", "manager123", "admin123"):
        assert secret not in login_src
    assert "NEXT_PUBLIC_DEMO_MODE" in login_src
    assert 'setItem("atc_token"' not in api_src
    assert 'getItem("atc_token"' not in api_src


def test_f011_query_returns_503_and_does_not_cache_on_llm_outage(client, monkeypatch):
    import httpx

    from config import Config
    from src.main import app, get_llm_service, get_search_service
    from src.retrieval.llm import LLMService

    admin_headers = _bootstrap_admin_headers(client)

    mock_search = MagicMock()
    mock_search.semantic_cache_lookup.return_value = None
    mock_search.search.return_value = [
        {
            "id": 1,
            "filename": "policy.md",
            "source_type": "confluence",
            "text": "Policy details",
            "allowed_groups": ["Public"],
            "rerank_score": 2.0,
        }
    ]

    monkeypatch.setattr(Config, "INFERENCE_BACKEND", "ollama")
    async def _down(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr("httpx.AsyncClient.post", _down)

    real_llm = LLMService()
    app.dependency_overrides[get_search_service] = lambda: mock_search
    app.dependency_overrides[get_llm_service] = lambda: real_llm
    try:
        res = client.post(
            "/query",
            json={"query": "What is the policy?"},
            headers=admin_headers,
        )
    finally:
        app.dependency_overrides.pop(get_search_service, None)
        app.dependency_overrides.pop(get_llm_service, None)

    assert res.status_code in (502, 503)
    mock_search.semantic_cache_set.assert_not_called()


def test_f019_query_audit_opens_dedicated_threadpool_session(client, monkeypatch):
    import inspect

    import src.db.connection as db_conn
    from src.main import app, get_llm_service, get_search_service, query_rag

    assert "db" not in inspect.signature(query_rag).parameters

    admin_headers = _bootstrap_admin_headers(client)
    mock_search = MagicMock()
    mock_search.semantic_cache_lookup.return_value = None
    mock_search.search.return_value = [
        {
            "id": 1,
            "filename": "policy.md",
            "source_type": "confluence",
            "text": "Details",
            "allowed_groups": ["Public"],
            "rerank_score": 2.0,
        }
    ]
    mock_llm = MagicMock()
    mock_llm.agenerate_answer = AsyncMock(return_value=("Answer [Source: policy.md]", ["policy.md"]))

    opened_closed = []
    orig_session_local = db_conn.SessionLocal

    def _tracked_session_local():
        sess = orig_session_local()
        orig_close = sess.close

        def _tracked_close():
            opened_closed.append("closed")
            return orig_close()

        opened_closed.append("opened")
        sess.close = _tracked_close
        return sess

    monkeypatch.setattr(db_conn, "SessionLocal", _tracked_session_local)
    app.dependency_overrides[get_search_service] = lambda: mock_search
    app.dependency_overrides[get_llm_service] = lambda: mock_llm
    try:
        res = client.post("/query", json={"query": "hello"}, headers=admin_headers)
    finally:
        app.dependency_overrides.pop(get_search_service, None)
        app.dependency_overrides.pop(get_llm_service, None)

    assert res.status_code == 200
    assert "opened" in opened_closed
    assert "closed" in opened_closed


def test_f022_health_live_and_ready_status_codes(client, monkeypatch):
    import src.db.connection as db_conn

    # Liveness probe always returns 200
    live = client.get("/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "alive"

    # Mock all deps up -> /health/ready and /health return 200
    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    monkeypatch.setattr("redis.Redis.from_url", lambda *a, **kw: mock_redis)
    monkeypatch.setattr(db_conn, "qdrant_client", MagicMock())
    ok_resp = MagicMock()
    ok_resp.raise_for_status.return_value = None
    monkeypatch.setattr("requests.get", lambda *a, **kw: ok_resp)

    ready = client.get("/health/ready")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ready"
    assert client.get("/health").status_code == 200

    # If Qdrant fails -> /health/ready and /health return 503
    broken_qdrant = MagicMock()
    broken_qdrant.get_collections.side_effect = RuntimeError("qdrant down")
    monkeypatch.setattr(db_conn, "qdrant_client", broken_qdrant)

    degraded = client.get("/health/ready")
    assert degraded.status_code == 503
    assert degraded.json()["qdrant"] is False
    assert degraded.json()["status"] == "degraded"
    assert client.get("/health").status_code == 503


def test_f024_prometheus_target_and_request_id_logging(client, project_root, caplog):
    import os

    import yaml

    prom_path = os.path.join(project_root, "prometheus.yml")
    with open(prom_path, encoding="utf-8") as f:
        prom_cfg = yaml.safe_load(f)
    targets = prom_cfg["scrape_configs"][0]["static_configs"][0]["targets"]
    assert "api:8000" in targets
    assert "host.docker.internal:8000" not in targets

    caplog.set_level("INFO")
    res = client.get("/health/live", headers={"X-Request-ID": "trace-abc-123"})
    assert res.status_code == 200
    assert res.headers.get("X-Request-ID") == "trace-abc-123"
    assert any("trace-abc-123" in rec.getMessage() for rec in caplog.records)
