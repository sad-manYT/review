import os
import subprocess
import sys
import uuid
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.dependencies import get_db
from app.main import app
from app.models import Category, RefreshToken, User
from app.services.category_service import MAX_CATEGORIES_PER_PROJECT
from tests.utils import API, add_member, auth_header, create_project, create_user

INITIAL_REVISION = "4962cd214505"


@pytest.fixture
def postgres() -> Generator[tuple[Engine, Callable[..., None]]]:
    dsn = os.getenv("TEST_POSTGRES_URL")
    if not dsn:
        pytest.skip("Set TEST_POSTGRES_URL to a disposable PostgreSQL database")

    url = make_url(dsn)
    assert url.drivername == "postgresql+psycopg"
    schema = f"review_{uuid.uuid4().hex}"
    root = create_engine(url)
    options = f"-csearch_path={schema} -clock_timeout=5000 -cstatement_timeout=10000"
    with root.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {schema}"))  # noqa: S608

    engine = create_engine(url, connect_args={"options": options})

    def alembic(*args: str) -> None:
        env = dict(os.environ, DATABASE_URL=dsn, PGOPTIONS=options)
        subprocess.run(  # noqa: S603
            [sys.executable, "-B", "-m", "alembic", *args], check=True, env=env, timeout=30
        )

    try:
        yield engine, alembic
    finally:
        engine.dispose()
        with root.begin() as conn:
            conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))  # noqa: S608
        root.dispose()


@pytest.fixture
def pg_client(postgres) -> Generator[TestClient]:
    engine, alembic = postgres
    alembic("upgrade", "head")
    sessions = sessionmaker(engine, autoflush=False, expire_on_commit=False)

    def override_get_db() -> Generator[Session]:
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client
    finally:
        app.dependency_overrides.pop(get_db)


def parallel(*requests):
    ready = Barrier(len(requests), timeout=10)

    def send(request):
        ready.wait()
        return request()

    with ThreadPoolExecutor(max_workers=len(requests)) as executor:
        return list(executor.map(send, requests))


def test_parallel_refresh_rotates_once_and_revokes_successor(pg_client, postgres):
    tokens = create_user(pg_client, "refresh_user")
    payload = {"refresh_token": tokens["refresh_token"]}

    def refresh():
        return pg_client.post(f"{API}/auth/refresh", json=payload)

    responses = parallel(refresh, refresh)
    assert sorted(response.status_code for response in responses) == [200, 401]
    with Session(postgres[0]) as db:
        records = db.scalars(select(RefreshToken)).all()
        assert len(records) == 2
        assert all(record.revoked for record in records)


def test_parallel_login_enforces_account_limit(pg_client, monkeypatch):
    monkeypatch.setattr(get_settings(), "auth_account_limit", 1)

    def login(email):
        return pg_client.post(f"{API}/auth/login", json={"email": email, "password": "Wrong123"})

    responses = parallel(lambda: login("absent@example.com"), lambda: login("ABSENT@example.com"))
    assert sorted(response.status_code for response in responses) == [401, 429]


def test_cleanup_auth_keeps_unexpired_refresh_tokens(pg_client, postgres, monkeypatch):
    from app import cli

    create_user(pg_client, "cleanup_user")
    engine, _ = postgres
    now = datetime.now(UTC)
    with Session(engine) as db:
        active = db.scalars(select(RefreshToken)).one()
        db.add(
            RefreshToken(
                user_id=active.user_id,
                token_hash="e" * 64,
                expires_at=now - timedelta(seconds=1),
            )
        )
        active_id = active.id
        db.commit()

    monkeypatch.setattr(cli, "SessionLocal", sessionmaker(engine))
    assert cli.main(["cleanup-auth"]) == 0
    with Session(engine) as db:
        assert db.scalars(select(RefreshToken.id)).all() == [active_id]


def test_parallel_categories_respect_project_limit(pg_client, postgres):
    tokens = create_user(pg_client, "category_owner")
    project = create_project(pg_client, tokens)
    project_id = uuid.UUID(project["id"])
    with Session(postgres[0]) as db:
        db.add_all(
            Category(project_id=project_id, name=f"Existing {i}")
            for i in range(MAX_CATEGORIES_PER_PROJECT - 1)
        )
        db.commit()

    def create(name):
        return pg_client.post(
            f"{API}/categories",
            json={"name": name, "project_id": project["id"]},
            headers=auth_header(tokens["access_token"]),
        )

    responses = parallel(lambda: create("First"), lambda: create("Second"))
    assert sorted(response.status_code for response in responses) == [201, 400]
    with Session(postgres[0]) as db:
        assert db.scalar(select(func.count()).select_from(Category)) == MAX_CATEGORIES_PER_PROJECT


def test_parallel_ownership_transfer_and_deactivation_keep_active_owner(pg_client, postgres):
    owner = create_user(pg_client, "project_owner")
    create_user(pg_client, "successor")
    admin = create_user(pg_client, "test_admin")
    project = create_project(pg_client, owner)
    member = add_member(pg_client, owner, project["id"], "successor", "editor")
    assert member.status_code == 201
    successor_id = member.json()["user_id"]
    with Session(postgres[0]) as db:
        db.execute(text("UPDATE users SET role = 'admin' WHERE username = 'test_admin'"))
        db.commit()

    transfer, deactivate = parallel(
        lambda: pg_client.post(
            f"{API}/projects/{project['id']}/transfer-ownership",
            json={"new_owner_id": successor_id},
            headers=auth_header(owner["access_token"]),
        ),
        lambda: pg_client.delete(
            f"{API}/users/{successor_id}",
            headers=auth_header(admin["access_token"]),
        ),
    )
    assert (transfer.status_code, deactivate.status_code) in {(200, 409), (400, 204)}
    with Session(postgres[0]) as db:
        active = db.execute(
            text("SELECT u.is_active FROM projects p JOIN users u ON u.id = p.owner_id")
        ).scalar_one()
        assert active


def test_upgrade_preserves_legacy_tags_and_task_links(postgres):
    engine, alembic = postgres
    alembic("upgrade", INITIAL_REVISION)
    owner, first, second, tag, orphan = (uuid.uuid4() for _ in range(5))
    with engine.begin() as db:
        db.execute(
            text("""
                INSERT INTO users (id, email, username, password_hash, role, is_active)
                VALUES (:id, 'owner@example.com', 'LegacyOwner', 'unused', 'user', true)
                """),
            {"id": owner},
        )
        for project in (first, second):
            db.execute(
                text("INSERT INTO projects (id, owner_id, title) VALUES (:id, :owner, 'Legacy')"),
                {"id": project, "owner": owner},
            )
            task = uuid.uuid4()
            db.execute(
                text("""
                    INSERT INTO tasks (id, project_id, creator_id, title, status, priority)
                    VALUES (:id, :project, :owner, 'Legacy', 'new', 'medium')
                    """),
                {"id": task, "project": project, "owner": owner},
            )
        db.execute(
            text("INSERT INTO tags (id, name) VALUES (:tag, 'used'), (:orphan, 'unassigned')"),
            {"tag": tag, "orphan": orphan},
        )
        db.execute(text("INSERT INTO task_tags SELECT id, :tag FROM tasks"), {"tag": tag})

    alembic("upgrade", "head")
    alembic("check")
    with engine.connect() as db:
        links = db.execute(
            text("""
                SELECT t.project_id, g.project_id, g.id, g.name
                FROM task_tags tt JOIN tasks t ON t.id = tt.task_id
                JOIN tags g ON g.id = tt.tag_id
                """)
        ).all()
        assert {(row[0], row[1], row[3]) for row in links} == {
            (first, first, "used"),
            (second, second, "used"),
        }
        assert tag in {row[2] for row in links}
        assert db.execute(
            text("SELECT name, project_id FROM tags WHERE id = :id"), {"id": orphan}
        ).one() == ("unassigned", None)

    with pytest.raises(IntegrityError), Session(engine) as db:
        db.add(User(email="OWNER@example.com", username="another", password_hash="unused"))
        db.commit()


def test_upgrade_with_case_collisions_leaves_data_and_revision_intact(postgres):
    engine, alembic = postgres
    alembic("upgrade", INITIAL_REVISION)
    with engine.begin() as db:
        db.execute(
            text("""
                INSERT INTO users (id, email, username, password_hash, role, is_active)
                VALUES
                    (gen_random_uuid(), 'one@example.com', 'LegacyUser', 'unused', 'user', true),
                    (gen_random_uuid(), 'two@example.com', 'legacyuser', 'unused', 'user', true)
                """)
        )

    with pytest.raises(subprocess.CalledProcessError):
        alembic("upgrade", "head")

    with engine.connect() as db:
        assert db.execute(text("SELECT count(*) FROM users")).scalar_one() == 2
        assert db.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            INITIAL_REVISION
        )
