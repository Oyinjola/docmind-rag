"""Tests for the database: saving, privacy between users, and positions."""

import json
import uuid

import psycopg
import pytest

from docmind import db, store

PAGE = "Cells make energy. Mitochondria do this."


@pytest.fixture
def alice(conn):
    return store.create_user(conn)


@pytest.fixture
def bob(conn):
    return store.create_user(conn)


def add_document(conn, user, data=b"%PDF alice"):
    doc, _ = store.create_document(conn, user, "notes.pdf", data)
    conn.execute(
        "INSERT INTO pages (document_id, user_id, page_number, width, height, text)"
        " VALUES (%s, %s, 1, 612, 792, %s)", (doc["id"], user, PAGE))
    return doc["id"]


def add_chunk(conn, user, doc, start=0, end=18, page=1, **extra):
    row = {"user_id": user, "document_id": doc, "chunk_index": 0, "page_number": page,
           "char_start": start, "char_end": end, "text": PAGE[start:end] or "x",
           "rects": json.dumps([[72, 72, 200, 84]]), **extra}
    marks = ", ".join(["%s"] * len(row))
    return conn.execute(f"INSERT INTO chunks ({', '.join(row)}) VALUES ({marks})"
                        " RETURNING *", list(row.values())).fetchone()


def add_passage(conn, user, doc, start=0, end=18):
    return conn.execute(
        "INSERT INTO passages (user_id, document_id, page_number, char_start, char_end,"
        " text, rects) VALUES (%s, %s, 1, %s, %s, %s, '[[72, 72, 200, 84]]') RETURNING id",
        (user, doc, start, end, PAGE[start:end])).fetchone()["id"]


def add_answer(conn, user, docs):
    q = conn.execute("INSERT INTO questions (user_id, text) VALUES (%s, 'What makes energy?')"
                     " RETURNING id", (user,)).fetchone()["id"]
    for doc in docs:
        conn.execute("INSERT INTO question_documents (question_id, document_id, user_id)"
                     " VALUES (%s, %s, %s)", (q, doc, user))
    return conn.execute(
        "INSERT INTO answers (user_id, question_id, text, model, retrieval_method)"
        " VALUES (%s, %s, 'Cells do [1].', 'test', 'tfidf') RETURNING id",
        (user, q)).fetchone()["id"]


def cite(conn, user, answer, passage, marker=1):
    conn.execute("INSERT INTO citations (answer_id, marker, user_id, passage_id)"
                 " VALUES (%s, %s, %s, %s)", (answer, marker, user, passage))


# ── Saving ──────────────────────────────────────────────────────────────────

def test_document_survives_closing_the_connection(test_url):
    data = b"%PDF \x00\xff binary"
    with db.connect(test_url) as first:
        user = store.create_user(first)
        doc, created = store.create_document(first, user, "notes.pdf", data)
        assert created and doc["status"] == "processing"
    try:
        with db.connect(test_url) as second:
            assert store.get_document(second, user, doc["id"])["filename"] == "notes.pdf"
            assert store.get_file(second, user, doc["id"]) == data
    finally:
        with db.connect(test_url) as cleanup:
            cleanup.execute("DELETE FROM users WHERE id = %s", (user,))


def test_migrating_twice_changes_nothing(conn):
    assert db.migrate(conn) == []


def test_failed_migration_leaves_nothing_behind(conn, tmp_path, monkeypatch):
    (tmp_path / "002_good.sql").write_text("CREATE TABLE half_done (id int);")
    (tmp_path / "003_bad.sql").write_text("CREATE TABLE oops (")
    monkeypatch.setattr(db, "MIGRATIONS_DIR", tmp_path)
    with pytest.raises(psycopg.errors.SyntaxError):
        db.migrate(conn)
    assert conn.execute("SELECT to_regclass('half_done') AS t").fetchone()["t"] is None


def test_same_file_twice_is_stored_once(conn, alice):
    first, _ = store.create_document(conn, alice, "a.pdf", b"same")
    second, created = store.create_document(conn, alice, "b.pdf", b"same")
    assert not created and second["id"] == first["id"]


def test_files_with_same_opening_are_different_documents(conn, alice):
    # The old app only looked at the first 200 characters.
    opening = b"x" * 500
    store.create_document(conn, alice, "a.pdf", opening + b"1")
    store.create_document(conn, alice, "b.pdf", opening + b"2")
    assert len(store.list_documents(conn, alice)) == 2


# ── Privacy between users ───────────────────────────────────────────────────

def test_users_cannot_see_or_delete_each_others_documents(conn, alice, bob):
    doc = add_document(conn, alice)
    assert store.list_documents(conn, bob) == []
    assert store.get_document(conn, bob, doc) is None
    assert store.get_file(conn, bob, doc) is None
    assert store.delete_document(conn, bob, doc) is False
    assert store.get_document(conn, alice, doc) is not None


def test_two_users_can_upload_the_same_file(conn, alice, bob):
    a, _ = store.create_document(conn, alice, "a.pdf", b"same")
    b, created = store.create_document(conn, bob, "a.pdf", b"same")
    assert created and a["id"] != b["id"]


@pytest.mark.parametrize("table", ["chunk", "passage", "question", "citation"])
def test_database_refuses_links_to_another_users_document(conn, alice, bob, table):
    doc = add_document(conn, alice)
    passage = add_passage(conn, alice, doc)
    bobs_answer = add_answer(conn, bob, [])
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        if table == "chunk":
            add_chunk(conn, bob, doc)
        elif table == "passage":
            add_passage(conn, bob, doc, 19, 30)
        elif table == "question":
            add_answer(conn, bob, [doc])
        else:
            cite(conn, bob, bobs_answer, passage)


# ── Positions, chunks and citations ─────────────────────────────────────────

def test_chunk_keeps_its_page_and_position(conn, alice):
    chunk = add_chunk(conn, alice, add_document(conn, alice), 19, 40)
    assert chunk["page_number"] == 1
    assert PAGE[chunk["char_start"]:chunk["char_end"]] == chunk["text"]
    assert chunk["rects"] == [[72, 72, 200, 84]]


@pytest.mark.parametrize("bad, error", [
    ({"start": -1}, psycopg.errors.CheckViolation),
    ({"start": 5, "end": 5}, psycopg.errors.CheckViolation),
    ({"page": 99}, psycopg.errors.ForeignKeyViolation),
    ({"rects": None}, psycopg.errors.NotNullViolation),
    ({"rects": "[]"}, psycopg.errors.CheckViolation),
    ({"embedding": str([0.1] * 1536)}, psycopg.errors.CheckViolation),  # no model name
    ({"embedding": "[1,2,3]", "embedding_model": "m"}, psycopg.errors.DataException),
])
def test_database_refuses_bad_chunks(conn, alice, bad, error):
    doc = add_document(conn, alice)
    with pytest.raises(error):
        add_chunk(conn, alice, doc, **bad)


def test_vector_search_finds_the_closest_chunk(conn, alice):
    doc = add_document(conn, alice)
    near, far = [1.0] + [0.0] * 1535, [0.0, 1.0] + [0.0] * 1534
    add_chunk(conn, alice, doc, embedding=str(far), embedding_model="m")
    add_chunk(conn, alice, doc, 19, 40, chunk_index=1, embedding=str(near), embedding_model="m")
    best = conn.execute("SELECT chunk_index FROM chunks WHERE user_id = %s"
                        " ORDER BY embedding <=> %s::vector LIMIT 1",
                        (alice, str(near))).fetchone()
    assert best["chunk_index"] == 1


def test_citation_survives_rebuilding_chunks(conn, alice):
    doc = add_document(conn, alice)
    add_chunk(conn, alice, doc)
    answer = add_answer(conn, alice, [doc])
    cite(conn, alice, answer, add_passage(conn, alice, doc))
    conn.execute("DELETE FROM chunks WHERE document_id = %s", (doc,))
    row = conn.execute("SELECT p.text, p.page_number FROM citations c"
                       " JOIN passages p ON p.id = c.passage_id"
                       " WHERE c.answer_id = %s", (answer,)).fetchone()
    assert row == {"text": "Cells make energy.", "page_number": 1}


def test_one_question_can_cover_two_documents(conn, alice):
    docs = [add_document(conn, alice, b"one"), add_document(conn, alice, b"two")]
    add_answer(conn, alice, docs)
    assert conn.execute("SELECT count(*) AS n FROM question_documents").fetchone()["n"] == 2


def test_deleting_a_document_removes_everything_from_it(conn, alice):
    doc = add_document(conn, alice)
    add_chunk(conn, alice, doc)
    cite(conn, alice, add_answer(conn, alice, [doc]), add_passage(conn, alice, doc))
    assert store.delete_document(conn, alice, doc)
    for table in ("document_files", "pages", "chunks", "passages", "citations",
                  "question_documents"):
        assert conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"] == 0, table


def test_missing_document_is_not_an_error(conn, alice):
    assert store.get_document(conn, alice, uuid.uuid4()) is None
    assert store.delete_document(conn, alice, uuid.uuid4()) is False
