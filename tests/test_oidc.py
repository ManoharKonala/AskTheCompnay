"""F-029: OIDC group mapping is limited to configured claims and known groups, and SSO logins get a session."""
import datetime

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://idp.example.com/realms/prod"
AUDIENCE = "askthecompany-app"
PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class _FakeSigningKey:
    key = PRIVATE_KEY.public_key()


class _FakeJWKS:
    def get_signing_key_from_jwt(self, token):
        return _FakeSigningKey()


@pytest.fixture()
def oidc(monkeypatch):
    import src.auth.oidc as oidc_mod
    from config import Config

    monkeypatch.setattr(Config, "AUTH_MODE", "oidc")
    monkeypatch.setattr(Config, "OIDC_ISSUER_URL", ISSUER)
    monkeypatch.setattr(Config, "OIDC_AUDIENCE", AUDIENCE)
    monkeypatch.setattr(Config, "OIDC_GROUP_CLAIMS", ("groups",))
    monkeypatch.setattr(Config, "OIDC_ALLOWED_GROUPS", ("Public", "HR", "admin", "ingestor"))
    monkeypatch.setattr(Config, "OIDC_ALLOWED_EMAIL_DOMAINS", ())
    monkeypatch.setattr(oidc_mod, "get_jwks_client", lambda: _FakeJWKS())
    return Config


def _token(**claims):
    now = datetime.datetime.now(datetime.UTC)
    payload = {"sub": "u-1", "iss": ISSUER, "aud": AUDIENCE, "exp": now + datetime.timedelta(minutes=5)}
    payload.update(claims)
    return pyjwt.encode(payload, PRIVATE_KEY, algorithm="RS256")


def test_unknown_groups_are_dropped(oidc):
    from src.auth.oidc import verify_oidc_token

    payload = verify_oidc_token(_token(groups=["HR", "superuser", "offline_access"]))
    assert payload["groups"] == ["HR", "Public"]


def test_only_configured_claims_are_read(oidc, monkeypatch):
    from src.auth.oidc import verify_oidc_token

    token = _token(groups=["HR"], roles=["admin"], realm_access={"roles": ["admin"]})
    assert "admin" not in verify_oidc_token(token)["groups"]

    monkeypatch.setattr(oidc, "OIDC_GROUP_CLAIMS", ("groups", "realm_access.roles"))
    assert "admin" in verify_oidc_token(token)["groups"]


def test_email_domain_allowlist_gates_every_login(oidc, monkeypatch):
    from src.auth.oidc import verify_oidc_token

    monkeypatch.setattr(oidc, "OIDC_ALLOWED_EMAIL_DOMAINS", ("example.com",))
    assert verify_oidc_token(_token(email="a@example.com", email_verified=True))["groups"] == ["Public"]
    assert verify_oidc_token(_token(email="a@other.com", email_verified=True)) == {}
    assert verify_oidc_token(_token(email="a@example.com", email_verified=False)) == {}
    assert verify_oidc_token(_token()) == {}


def test_oidc_session_sets_the_cookie_and_me_works(client, oidc):
    token = _token(preferred_username="alice", groups=["HR"])

    res = client.post("/auth/oidc/session", headers={"Authorization": f"Bearer {token}"})

    assert res.status_code == 200, res.text
    assert res.json() == {"username": "alice", "groups": ["HR", "Public"]}
    cookie = res.headers["set-cookie"]
    assert "HttpOnly" in cookie and f"{oidc.AUTH_COOKIE_NAME}=" in cookie
    me = client.get("/auth/me", headers={"X-Requested-With": "XMLHttpRequest"})
    assert me.status_code == 200 and me.json()["username"] == "alice"


def test_oidc_session_rejects_bad_tokens_and_local_mode(client, oidc, monkeypatch):
    bad = _token(aud="other-app")
    assert client.post("/auth/oidc/session", headers={"Authorization": f"Bearer {bad}"}).status_code == 401
    assert client.post("/auth/oidc/session").status_code == 401

    monkeypatch.setattr(oidc, "AUTH_MODE", "local")
    res = client.post("/auth/oidc/session", headers={"Authorization": f"Bearer {_token()}"})
    assert res.status_code == 400
