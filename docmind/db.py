"""Connect to Postgres and keep its tables up to date.

Create or update the tables with:  python -m docmind.db
"""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_MIGRATION_LOCK = 715_2026  # any fixed number; stops two migrations overlapping


def database_url() -> str:
    load_dotenv()
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError(
            "DATABASE_URL is not set. Copy .env.example to .env and try again."
        )
    return url


def connect(url: str | None = None) -> psycopg.Connection:
    """Open a connection. `with connect() as conn:` saves on success, and undoes
    everything if an error happens inside the block."""
    return psycopg.connect(url or database_url(), row_factory=dict_row,
                           connect_timeout=15)  # a sleeping host takes a moment


def migrate(conn: psycopg.Connection) -> list[str]:
    """Run each migration file that hasn't run yet, in order. Returns their names.

    All or nothing: if one file fails, none of this run is kept.
    """
    applied = []
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (_MIGRATION_LOCK,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " name text PRIMARY KEY,"
            " applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            if path.name in done:
                continue
            conn.execute(path.read_text(encoding="utf-8"))
            conn.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (path.name,))
            applied.append(path.name)
    return applied


if __name__ == "__main__":
    with connect() as connection:
        names = migrate(connection)
    print(f"Applied: {', '.join(names)}" if names else "Database is already up to date.")
