import pytest
from sqlalchemy import select

from app import cli
from app.core.security import verify_password
from app.models import User
from app.models.enums import UserRole
from tests.utils import DEFAULT_PASSWORD, register


@pytest.fixture(autouse=True)
def use_test_database(monkeypatch, session_factory):
    monkeypatch.setattr(cli, "SessionLocal", session_factory)


def test_create_admin_validates_and_stores_password_hash(monkeypatch, db_session):
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: DEFAULT_PASSWORD)

    assert cli.main(["create-admin", "--email", "Admin@Example.com", "--username", "Admin"]) == 0

    admin = db_session.scalars(select(User)).one()
    assert (admin.email, admin.username, admin.role) == (
        "admin@example.com",
        "admin",
        UserRole.ADMIN,
    )
    assert admin.password_hash != DEFAULT_PASSWORD
    assert verify_password(DEFAULT_PASSWORD, admin.password_hash)


def test_create_admin_promotes_existing_email_without_replacing_credentials(client, db_session):
    assert register(client).status_code == 202
    original = db_session.scalars(select(User)).one()
    original_hash = original.password_hash

    assert cli.main(["create-admin", "--email", original.email.upper(), "--username", "admin"]) == 0

    db_session.refresh(original)
    assert original.role == UserRole.ADMIN
    assert original.username == "user"
    assert original.password_hash == original_hash


def test_create_admin_rejects_weak_password(monkeypatch, db_session):
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: "weak")

    assert cli.main(["create-admin", "--email", "admin@example.com", "--username", "admin"]) == 1
    assert db_session.scalars(select(User)).all() == []


def test_create_admin_rejects_taken_username_without_promoting_user(
    client, monkeypatch, db_session
):
    assert register(client).status_code == 202
    monkeypatch.setattr(cli.getpass, "getpass", lambda _: DEFAULT_PASSWORD)

    assert cli.main(["create-admin", "--email", "admin@example.com", "--username", "USER"]) == 1

    original = db_session.scalars(select(User)).one()
    assert original.role == UserRole.USER
