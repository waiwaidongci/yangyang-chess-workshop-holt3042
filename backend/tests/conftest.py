"""Shared fixtures for database-backed selection tests.

Set ``SELECTION_TEST_DATABASE_URL`` to a throwaway PostgreSQL database.  The
schema in that database is dropped and rebuilt, so never point it at real data.
"""
import os

import pytest

TEST_URL = os.getenv("SELECTION_TEST_DATABASE_URL")

requires_db = pytest.mark.skipif(not TEST_URL, reason="Set SELECTION_TEST_DATABASE_URL to run.")


@pytest.fixture(scope="session")
def app_env():
    if not TEST_URL:
        pytest.skip("SELECTION_TEST_DATABASE_URL is not set.")
    os.environ["DATABASE_URL"] = TEST_URL
    os.environ["JWT_SECRET"] = "t" * 40
    os.environ["SEED_DEMO"] = "false"
    os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6399/0")
    yield


@pytest.fixture(scope="session")
def database(app_env):
    import psycopg

    with psycopg.connect(TEST_URL, autocommit=True) as raw:
        raw.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")

    # Auth and ingestion use a Redis write quota; tests run without Redis.
    import src.cache as cache
    cache.write_allowed = lambda *args, **kwargs: True
    import src.routes.auth as auth_route
    auth_route.write_allowed = cache.write_allowed

    from src.database import migrate, pool
    from src.enums import Role
    from src.models import users
    from src.security import password_digest

    pool.open(wait=True)
    migrate()
    with pool.connection() as conn:
        for role in Role:
            users.insert(conn, role.value, role.value, password_digest("Local-chess-2026!"))
    yield pool
    pool.close()


@pytest.fixture(scope="session")
def client(database):
    from fastapi.testclient import TestClient

    from src.app import app

    with TestClient(app) as test_client:
        yield test_client
