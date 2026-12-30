"""Limits on how much, and how often, people can use DocMind."""

from uuid import UUID

import psycopg

MAX_UPLOAD_MB = 20
MAX_PAGES = 300
MAX_DOCUMENTS = 20  # per user
MAX_TOTAL_PAGES = 600  # per user; word search loads all of a user's text into memory
MAX_QUESTION_CHARS = 500

# (how many, in how many minutes)
UPLOADS = (20, 60)          # per user
QUESTIONS = (30, 60)        # per user
WRONG_PASSCODES = (30, 15)  # everyone together, so changing address doesn't help

_LOCK = 715_2028


class LimitError(Exception):
    """A limit was reached. The message is written for the user."""


def count_event(conn: psycopg.Connection, kind: str, limit: tuple[int, int], message: str,
                user_id: UUID | None = None) -> None:
    """Count one more event, or raise LimitError if there have been too many."""
    check_events(conn, kind, limit, message, user_id)
    conn.execute("DELETE FROM rate_events WHERE created_at < now() - interval '1 day'")
    conn.execute("INSERT INTO rate_events (kind, user_id) VALUES (%s, %s)", (kind, user_id))


def check_events(conn: psycopg.Connection, kind: str, limit: tuple[int, int], message: str,
                 user_id: UUID | None = None) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (_LOCK, f"{kind}{user_id}"))
    most, minutes = limit
    recent = conn.execute(
        "SELECT count(*) AS n FROM rate_events WHERE kind = %s"
        " AND user_id IS NOT DISTINCT FROM %s"
        " AND created_at > now() - make_interval(mins => %s)",
        (kind, user_id, minutes)).fetchone()["n"]
    if recent >= most:
        raise LimitError(message)


def check_storage(conn: psycopg.Connection, user_id: UUID, max_storage_mb: int) -> None:
    """Call after adding a document, before saving it for good."""
    count = conn.execute("SELECT count(*) AS n FROM documents WHERE user_id = %s",
                         (user_id,)).fetchone()["n"]
    if count > MAX_DOCUMENTS:
        raise LimitError(f"You can keep up to {MAX_DOCUMENTS} documents. Delete one first.")
    pages = conn.execute("SELECT count(*) AS n FROM pages WHERE user_id = %s",
                         (user_id,)).fetchone()["n"]
    if pages > MAX_TOTAL_PAGES:
        raise LimitError(f"You can keep up to {MAX_TOTAL_PAGES} pages in total."
                         " Delete a document first.")
    total = conn.execute("SELECT coalesce(sum(octet_length(data)), 0) AS n"
                         " FROM document_files").fetchone()["n"]
    if total > max_storage_mb * 1024 * 1024:
        raise LimitError("DocMind's storage is full, so this file wasn't saved.")
