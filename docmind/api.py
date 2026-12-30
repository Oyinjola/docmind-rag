"""The DocMind web API.

Start it with:  python -m flask --app docmind.api run --port 5051
"""

import os
import re
from datetime import timedelta
from io import BytesIO
from uuid import UUID

import psycopg
from dotenv import load_dotenv
from flask import Flask, abort, jsonify, request, send_file, session
from werkzeug.exceptions import HTTPException

from docmind import answering, db, search, store
from docmind.ai import AIError, OpenAIClient
from docmind.pdf import PdfError, read_pdf

MAX_UPLOAD_MB = 20
MAX_QUESTION_CHARS = 500


def create_app(database_url: str | None = None, secret_key: str | None = None,
               ai=None) -> Flask:
    """Tests pass their own database, key and stand-in AI."""
    load_dotenv()
    ai = ai or OpenAIClient()
    secret_key = secret_key or os.getenv("SECRET_KEY")
    if not secret_key:
        raise RuntimeError("SECRET_KEY is not set. See .env.example for how to make one.")

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key,
        MAX_CONTENT_LENGTH=MAX_UPLOAD_MB * 1024 * 1024,
        PERMANENT_SESSION_LIFETIME=timedelta(days=365),
        SESSION_COOKIE_SAMESITE="Lax",
    )

    @app.post("/api/documents")
    def upload():
        file = request.files.get("file")
        if file is None or not file.filename:
            abort(400, "Choose a PDF to upload.")
        data = file.read()
        # Leaving this block with an error undoes everything, so a document that
        # can't be read is never half saved.
        with db.connect(database_url) as conn:
            user_id = _current_user(conn) or store.create_user(conn)
            doc, created = store.create_document(conn, user_id, _clean_name(file.filename), data)
            if created:
                doc = store.save_pages(conn, user_id, doc["id"], read_pdf(data))
        # Only reached once the database has confirmed the save.
        session.permanent = True
        session["user_id"] = str(user_id)
        return jsonify(document=_document_json(doc), created=created), 201 if created else 200

    @app.get("/api/documents")
    def list_documents():
        with db.connect(database_url) as conn:
            user_id = _current_user(conn)
            docs = store.list_documents(conn, user_id) if user_id else []
        return jsonify(documents=[_document_json(d) for d in docs])

    @app.get("/api/documents/<uuid:document_id>")
    def get_document(document_id: UUID):
        with db.connect(database_url) as conn:
            user_id = _current_user(conn)
            doc = store.get_document(conn, user_id, document_id) if user_id else None
        if doc is None:
            abort(404, "Document not found.")
        return jsonify(document=_document_json(doc))

    @app.get("/api/documents/<uuid:document_id>/file")
    def get_file(document_id: UUID):
        with db.connect(database_url) as conn:
            user_id = _current_user(conn)
            data = store.get_file(conn, user_id, document_id) if user_id else None
        if data is None:
            abort(404, "Document not found.")
        response = send_file(BytesIO(data), mimetype="application/pdf")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.delete("/api/documents/<uuid:document_id>")
    def delete_document(document_id: UUID):
        with db.connect(database_url) as conn:
            user_id = _current_user(conn)
            deleted = bool(user_id) and store.delete_document(conn, user_id, document_id)
        if not deleted:
            abort(404, "Document not found.")
        return "", 204

    @app.post("/api/questions")
    def ask():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400, "Send the question as JSON.")
        question = body.get("question")
        question = question.replace("\x00", "").strip() if isinstance(question, str) else ""
        if not question:
            abort(400, "Type a question first.")
        if len(question) > MAX_QUESTION_CHARS:
            abort(400, f"Keep the question under {MAX_QUESTION_CHARS} characters.")
        method = body.get("method", "hybrid")
        if method not in search.METHODS:
            abort(400, f"The search method must be one of: {', '.join(search.METHODS)}.")

        with db.connect(database_url) as conn:
            user_id = _current_user(conn)
            ready = [d["id"] for d in store.list_documents(conn, user_id)
                     if d["status"] == "ready"] if user_id else []
        if not ready:
            abort(400, "Upload a PDF before asking a question.")
        chosen = body.get("document_ids")
        if chosen is not None:
            if not isinstance(chosen, list) or not chosen:
                abort(400, "Choose at least one document.")
            chosen = {str(c) for c in chosen}
            if not chosen <= {str(d) for d in ready}:
                abort(404, "Document not found.")
            ready = [d for d in ready if str(d) in chosen]

        question_id = answering.ask(lambda: db.connect(database_url), ai, user_id, ready,
                                    question, method)
        with db.connect(database_url) as conn:
            [row] = store.list_questions(conn, user_id, question_id)
        return jsonify(_question_json(row)), 201

    @app.get("/api/questions")
    def list_questions():
        with db.connect(database_url) as conn:
            user_id = _current_user(conn)
            rows = store.list_questions(conn, user_id) if user_id else []
        return jsonify(questions=[_question_json(r) for r in rows])

    @app.errorhandler(AIError)
    def ai_failed(e):
        app.logger.error("AI error: %s (%r)", e, e.__cause__)
        return jsonify(error=str(e)), 502

    @app.errorhandler(PdfError)
    def unusable_pdf(e):
        return jsonify(error=str(e)), 422

    @app.errorhandler(413)
    def too_large(e):
        return jsonify(error=f"This file is too big. The limit is {MAX_UPLOAD_MB} MB."), 413

    @app.errorhandler(psycopg.OperationalError)
    def database_down(e):
        app.logger.error("Database error: %s", e)
        return jsonify(error="The database isn't available. Nothing was saved."), 503

    @app.errorhandler(HTTPException)
    def http_error(e):
        return jsonify(error=e.description), e.code

    return app


def _current_user(conn) -> UUID | None:
    """The user in this browser's signed cookie, if they still exist."""
    value = session.get("user_id")
    if value is None:
        return None
    user_id = UUID(value)
    return user_id if store.user_exists(conn, user_id) else None


def _clean_name(filename: str) -> str:
    """A name safe to store and show. It is never used as a path."""
    name = re.split(r"[/\\]", filename)[-1]
    name = "".join(c for c in name if c.isprintable()).strip()
    return name[:200] or "document.pdf"


def _document_json(doc: dict) -> dict:
    return {
        "id": str(doc["id"]),
        "filename": doc["filename"],
        "status": doc["status"],
        "page_count": doc["page_count"],
        "pages_without_text": doc["pages_without_text"],
        "chunk_count": doc["chunk_count"],
        "created_at": doc["created_at"].isoformat(),
    }


def _question_json(row: dict) -> dict:
    return {
        "id": str(row["id"]),
        "question": row["question"],
        "answer": row["answer"],
        "found": row["answer"] != answering.NOT_FOUND,
        "method": row["retrieval_method"],
        "model": row["model"],
        "created_at": row["created_at"].isoformat(),
        "citations": [{
            "marker": c["marker"],
            "document_id": str(c["document_id"]),
            "filename": c["filename"],
            "page_number": c["page_number"],
            "page_width": c["page_width"],
            "page_height": c["page_height"],
            "text": c["text"],
            "rects": c["rects"],
        } for c in row["citations"]],
    }
