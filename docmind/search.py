"""Find the chunks most likely to answer a question.

Three methods, so they can be compared later:
  tfidf      matches words, using the original code in rag_engine.py
  embedding  matches meaning, using OpenAI embeddings and pgvector
  hybrid     combines the two rankings
"""

from uuid import UUID

import psycopg

from docmind.ai import EMBEDDING_MODEL
from rag_engine import VectorStore

METHODS = ("tfidf", "embedding", "hybrid")

_POOL = 20   # how many results hybrid takes from each method
_RRF_K = 60  # the usual value; softens the gap between 1st and 2nd place

_COLUMNS = "id, document_id, page_number, char_start, char_end, text, rects"


def search(conn: psycopg.Connection, user_id: UUID, document_ids: list[UUID],
           question: str, method: str, top_k: int,
           question_vector: list[float] | None = None) -> list[dict]:
    """The best chunks first. question_vector is needed unless method is tfidf."""
    if method == "tfidf":
        return _tfidf(conn, user_id, document_ids, question, top_k)
    if method == "embedding":
        return _embedding(conn, user_id, document_ids, question_vector, top_k)
    if method == "hybrid":
        return _combine(_tfidf(conn, user_id, document_ids, question, _POOL),
                        _embedding(conn, user_id, document_ids, question_vector, _POOL))[:top_k]
    raise ValueError(f"Unknown search method: {method}")


def _tfidf(conn, user_id, document_ids, question, top_k) -> list[dict]:
    baseline = VectorStore()
    baseline.chunks = conn.execute(
        f"SELECT {_COLUMNS} FROM chunks WHERE user_id = %s AND document_id = ANY(%s)"
        " ORDER BY id", (user_id, document_ids)).fetchall()
    if not baseline.chunks:
        return []
    baseline._refit()
    return [{k: v for k, v in chunk.items() if k != "score"}
            for chunk in baseline.search(question, top_k=top_k)]


def _embedding(conn, user_id, document_ids, question_vector, top_k) -> list[dict]:
    return conn.execute(
        f"SELECT {_COLUMNS} FROM chunks WHERE user_id = %s AND document_id = ANY(%s)"
        " AND embedding_model = %s ORDER BY embedding <=> %s::vector, id LIMIT %s",
        (user_id, document_ids, EMBEDDING_MODEL, str(question_vector), top_k)).fetchall()


def _combine(*rankings: list[dict]) -> list[dict]:
    """Reciprocal rank fusion: each list gives a chunk 1 / (60 + its place), and the
    points are added up. It compares places because the scores aren't comparable."""
    points, chunks = {}, {}
    for ranking in rankings:
        for place, chunk in enumerate(ranking, 1):
            chunks[chunk["id"]] = chunk
            points[chunk["id"]] = points.get(chunk["id"], 0) + 1 / (_RRF_K + place)
    return [chunks[i] for i in sorted(points, key=lambda i: (-points[i], i))]


def chunks_without_embeddings(conn: psycopg.Connection, user_id: UUID,
                              document_ids: list[UUID]) -> list[dict]:
    return conn.execute(
        "SELECT id, text FROM chunks WHERE user_id = %s AND document_id = ANY(%s)"
        " AND embedding_model IS DISTINCT FROM %s ORDER BY id",
        (user_id, document_ids, EMBEDDING_MODEL)).fetchall()


def save_embeddings(conn: psycopg.Connection, chunk_ids: list[int],
                    vectors: list[list[float]]) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "UPDATE chunks SET embedding = %s::vector, embedding_model = %s WHERE id = %s",
            [(str(v), EMBEDDING_MODEL, i) for i, v in zip(chunk_ids, vectors, strict=True)])
