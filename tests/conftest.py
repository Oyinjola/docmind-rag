"""Shared test setup. Tests use a separate database, never your real one."""

import psycopg
import pytest
from psycopg import conninfo, sql

from docmind import db


@pytest.fixture(scope="session")
def test_url():
    """A fresh database named after yours plus "_test", rebuilt on every run."""
    main_url = db.database_url()
    name = conninfo.conninfo_to_dict(main_url)["dbname"] + "_test"
    url = conninfo.make_conninfo(main_url, dbname=name)
    try:
        admin = psycopg.connect(main_url, autocommit=True, connect_timeout=5)
    except psycopg.OperationalError as e:
        pytest.exit(f"Can't reach the database. Is 'docker compose up -d' running?\n{e}", 1)
    with admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
                      .format(sql.Identifier(name)))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    with db.connect(url) as conn:
        db.migrate(conn)
    return url


@pytest.fixture
def conn(test_url):
    """A connection whose changes are undone after each test."""
    connection = db.connect(test_url)
    yield connection
    connection.rollback()
    connection.close()


PASSCODE = "test-passcode"


@pytest.fixture
def visitor():
    """Makes a browser that has already entered the passcode."""
    def make(app):
        client = app.test_client()
        assert client.post("/api/login", json={"passcode": PASSCODE}).status_code == 204
        return client
    return make
