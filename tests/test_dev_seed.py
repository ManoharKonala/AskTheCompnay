"""Dev-only demo user seeding: the Next.js login works on a fresh dev database, never in production."""
import secrets

from config import Config

# Generated per run so no password literal is committed.
GUEST_PASS = secrets.token_urlsafe(12)
HR_PASS = secrets.token_urlsafe(12)
ORIGINAL_PASS = secrets.token_urlsafe(12)
CHANGED_PASS = secrets.token_urlsafe(12)


def _users(db_session):
    from src.db.models import User

    return {u.username: u for u in db_session.query(User).all()}


DEMO = (
    ("guest", GUEST_PASS, ("Public",)),
    ("hr_staff", HR_PASS, ("HR", "Public")),
    ("manager", "", ("Management", "Public")),  # no password configured: skipped
    ("planted", "<your_guest_password>", ("Public",)),  # .env.example placeholder: skipped
)


def test_dev_seeds_configured_demo_users_with_their_groups(monkeypatch, db_session):
    from src.auth.jwt import verify_password
    from src.main import seed_dev_demo_users

    monkeypatch.setattr(Config, "APP_ENV", "dev")
    monkeypatch.setattr(Config, "DEMO_USERS", DEMO)

    seed_dev_demo_users()

    users = _users(db_session)
    assert set(users) == {"guest", "hr_staff"}
    assert sorted(users["hr_staff"].groups) == ["HR", "Public"]
    assert verify_password(GUEST_PASS, users["guest"].hashed_password)


def test_dev_seeding_never_changes_existing_users(monkeypatch, db_session):
    from src.auth.jwt import get_password_hash, verify_password
    from src.db.models import User
    from src.main import seed_dev_demo_users

    db_session.add(User(username="guest", hashed_password=get_password_hash(ORIGINAL_PASS), groups=["Public"]))
    db_session.commit()
    monkeypatch.setattr(Config, "APP_ENV", "dev")
    monkeypatch.setattr(Config, "DEMO_USERS", (("guest", CHANGED_PASS, ("HR", "Public")),))

    seed_dev_demo_users()

    db_session.expire_all()
    guest = _users(db_session)["guest"]
    assert guest.groups == ["Public"]
    assert verify_password(ORIGINAL_PASS, guest.hashed_password)


def test_production_never_seeds_demo_users(monkeypatch, db_session):
    from src.main import seed_dev_demo_users

    monkeypatch.setattr(Config, "APP_ENV", "production")
    monkeypatch.setattr(Config, "DEMO_USERS", DEMO)

    seed_dev_demo_users()

    assert _users(db_session) == {}
