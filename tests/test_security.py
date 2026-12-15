"""F-047 to F-052: open databases, unnamed audit rows, late access removal, files replaced by name, plain HTTP."""
import re
from pathlib import Path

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
