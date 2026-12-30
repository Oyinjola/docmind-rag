"""Save and load documents.

Every function that touches a document needs a user_id and filters by it, so one
user can never see or delete another user's files.
"""

import hashlib
from uuid import UUID

import psycopg

_COLUMNS = "id, filename, sha256, status, error, created_at"


def create_user(conn: psycopg.Connection) -> UUID:
    return conn.execute("INSERT INTO users DEFAULT VALUES RETURNING id").fetchone()["id"]


def create_document(conn: psycopg.Connection, user_id: UUID, filename: str,
                    data: bytes) -> tuple[dict, bool]:
    """Save a file. Returns (document, created).

    If this user already uploaded the same file, returns that one and created=False.
    """
    digest = hashlib.sha256(data).hexdigest()
    with conn.transaction():
        doc = conn.execute(
            f"INSERT INTO documents (user_id, filename, sha256) VALUES (%s, %s, %s)"
            f" ON CONFLICT (user_id, sha256) DO NOTHING RETURNING {_COLUMNS}",
            (user_id, filename, digest),
        ).fetchone()
        if doc is None:
            existing = conn.execute(
                f"SELECT {_COLUMNS} FROM documents WHERE user_id = %s AND sha256 = %s",
                (user_id, digest),
            ).fetchone()
            return existing, False
        conn.execute(
            "INSERT INTO document_files (document_id, user_id, data) VALUES (%s, %s, %s)",
            (doc["id"], user_id, data),
        )
        return doc, True


def list_documents(conn: psycopg.Connection, user_id: UUID) -> list[dict]:
    """This user's documents, newest first."""
    return conn.execute(
        f"SELECT {_COLUMNS} FROM documents WHERE user_id = %s"
        " ORDER BY created_at DESC, id", (user_id,),
    ).fetchall()


def get_document(conn: psycopg.Connection, user_id: UUID, document_id: UUID) -> dict | None:
    return conn.execute(
        f"SELECT {_COLUMNS} FROM documents WHERE id = %s AND user_id = %s",
        (document_id, user_id),
    ).fetchone()


def get_file(conn: psycopg.Connection, user_id: UUID, document_id: UUID) -> bytes | None:
    row = conn.execute(
        "SELECT data FROM document_files WHERE document_id = %s AND user_id = %s",
        (document_id, user_id),
    ).fetchone()
    return row["data"] if row else None


def delete_document(conn: psycopg.Connection, user_id: UUID, document_id: UUID) -> bool:
    """Delete a document with its pages, chunks, passages and citations."""
    return conn.execute(
        "DELETE FROM documents WHERE id = %s AND user_id = %s", (document_id, user_id)
    ).rowcount == 1
