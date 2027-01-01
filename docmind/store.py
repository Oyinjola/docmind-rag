"""Save and load documents, questions and answers.

Every function here that reads or changes something needs a user_id and filters by it, so one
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


# ── Questions and answers ────────────────────────────────────────────────────

def save_answer(conn: psycopg.Connection, user_id: UUID, document_ids: list[UUID],
                question: str, text: str, model: str, method: str,
                passages: list[dict]) -> UUID:
    """Save a question with its answer. passages[0] is marker [1], and so on.
    Returns the question's id."""
    with conn.transaction(), conn.cursor() as cur:
        question_id = cur.execute(
            "INSERT INTO questions (user_id, text) VALUES (%s, %s) RETURNING id",
            (user_id, question)).fetchone()["id"]
        cur.executemany(
            "INSERT INTO question_documents (question_id, document_id, user_id)"
            " VALUES (%s, %s, %s)", [(question_id, d, user_id) for d in document_ids])
        answer_id = cur.execute(
            "INSERT INTO answers (user_id, question_id, text, model, retrieval_method)"
            " VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (user_id, question_id, text, model, method)).fetchone()["id"]
        for marker, p in enumerate(passages, 1):
            # The same words cited twice share one passage.
            passage_id = cur.execute(
                "INSERT INTO passages (user_id, document_id, page_number, char_start,"
                " char_end, text, rects) VALUES (%s, %s, %s, %s, %s, %s, %s)"
                " ON CONFLICT (document_id, page_number, char_start, char_end)"
                " DO UPDATE SET rects = EXCLUDED.rects RETURNING id",
                (user_id, p["document_id"], p["page_number"], p["char_start"],
                 p["char_end"], p["text"], Jsonb(p["rects"]))).fetchone()["id"]
            cur.execute(
                "INSERT INTO citations (answer_id, marker, user_id, passage_id)"
                " VALUES (%s, %s, %s, %s)", (answer_id, marker, user_id, passage_id))
    return question_id


def list_questions(conn: psycopg.Connection, user_id: UUID,
                   question_id: UUID | None = None) -> list[dict]:
    """This user's questions with their answers and citations, oldest first.
    Give question_id to get just that one."""
    rows = conn.execute(
        "SELECT q.id, q.text AS question, q.created_at, a.id AS answer_id,"
        " a.text AS answer, a.model, a.retrieval_method"
        " FROM questions q JOIN answers a ON a.question_id = q.id"
        " WHERE q.user_id = %(user)s AND (%(id)s::uuid IS NULL OR q.id = %(id)s)"
        " ORDER BY q.created_at, q.id", {"user": user_id, "id": question_id}).fetchall()
    citations = conn.execute(
        "SELECT c.answer_id, c.marker, p.document_id, d.filename, p.page_number,"
        " p.text, p.rects, pg.width AS page_width, pg.height AS page_height"
        " FROM citations c JOIN passages p ON p.id = c.passage_id"
        " JOIN documents d ON d.id = p.document_id"
        " JOIN pages pg ON pg.document_id = p.document_id AND pg.page_number = p.page_number"
        " WHERE c.user_id = %s AND c.answer_id = ANY(%s) ORDER BY c.marker",
        (user_id, [r["answer_id"] for r in rows])).fetchall()
    for row in rows:
        row["citations"] = [c for c in citations if c["answer_id"] == row["answer_id"]]
    return rows
