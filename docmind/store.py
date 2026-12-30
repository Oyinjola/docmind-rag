"""Save and load documents.

Every function that touches a document needs a user_id and filters by it, so one
user can never see or delete another user's files.
"""

import hashlib
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from docmind.chunking import chunk_page
from docmind.pdf import Page, highlight_rects

_COLUMNS = (
    "id, filename, sha256, status, error, created_at,"
    " (SELECT count(*) FROM pages p WHERE p.document_id = documents.id) AS page_count,"
    " (SELECT count(*) FROM pages p WHERE p.document_id = documents.id"
    "  AND p.text !~ '\\S') AS pages_without_text,"
    " (SELECT count(*) FROM chunks c WHERE c.document_id = documents.id) AS chunk_count"
)


def create_user(conn: psycopg.Connection) -> UUID:
    return conn.execute("INSERT INTO users DEFAULT VALUES RETURNING id").fetchone()["id"]


def user_exists(conn: psycopg.Connection, user_id: UUID) -> bool:
    return conn.execute("SELECT 1 FROM users WHERE id = %s", (user_id,)).fetchone() is not None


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


def save_pages(conn: psycopg.Connection, user_id: UUID, document_id: UUID,
               pages: list[Page]) -> dict:
    """Save a document's pages and chunks, then mark it ready. Returns the document."""
    page_rows, chunk_rows = [], []
    for page in pages:
        page_rows.append((document_id, user_id, page.number, page.width, page.height,
                          page.text))
        for chunk in chunk_page(page.text):
            rects = highlight_rects(page.boxes[chunk.start:chunk.end])
            chunk_rows.append((user_id, document_id, len(chunk_rows), page.number,
                               chunk.start, chunk.end, chunk.text, Jsonb(rects)))
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO pages (document_id, user_id, page_number, width, height, text)"
            " VALUES (%s, %s, %s, %s, %s, %s)", page_rows)
        cur.executemany(
            "INSERT INTO chunks (user_id, document_id, chunk_index, page_number,"
            " char_start, char_end, text, rects)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)", chunk_rows)
        cur.execute("UPDATE documents SET status = 'ready' WHERE id = %s AND user_id = %s",
                    (document_id, user_id))
    return get_document(conn, user_id, document_id)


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
