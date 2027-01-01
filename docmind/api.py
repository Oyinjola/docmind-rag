"""The DocMind web API.

Start it with:  python -m flask --app docmind.api run --port 5051
"""

import hashlib
import hmac
import os
import re
import threading
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from uuid import UUID

import psycopg
from dotenv import load_dotenv
from flask import Flask, abort, g, jsonify, request, send_file, session
from werkzeug.exceptions import HTTPException

from docmind import answering, db, limits, search, store
from docmind.ai import AIError, OpenAIClient
from docmind.budget import Budget, BudgetError, monthly_limit
from docmind.limits import MAX_PAGES, MAX_QUESTION_CHARS, MAX_UPLOAD_MB, LimitError
from docmind.pdf import PdfError, read_pdf

MIN_PASSCODE_CHARS = 8

# The built React page. It only exists after `npm run build`; during development
# the page has its own server instead.
FRONTEND = Path(__file__).parent.parent / "frontend" / "dist"

# Big PDFs use a lot of memory, so they're read one at a time.
_UPLOADING = threading.Lock()


def create_app(database_url: str | None = None, secret_key: str | None = None,
               passcode: str | None = None, ai=None) -> Flask:
    """Tests pass their own database, key, passcode and stand-in AI."""
    load_dotenv()

    def connect():
        return db.connect(database_url)

    ai = ai or OpenAIClient(Budget(connect, monthly_limit()))
    max_storage_mb = int(os.getenv("MAX_STORAGE_MB") or 300)
    secret_key = secret_key or os.getenv("SECRET_KEY")
    if not secret_key:
        raise RuntimeError("SECRET_KEY is not set. See .env.example for how to make one.")
    passcode = passcode or os.getenv("PASSCODE") or ""
    if len(passcode) < MIN_PASSCODE_CHARS:
        raise RuntimeError(f"PASSCODE must be set to at least {MIN_PASSCODE_CHARS} characters."
                           " See .env.example.")
    # Kept in the cookie to show who has logged in. It can't be turned back into the
    # passcode, and changing the passcode logs everyone out.
    pass_id = hmac.new(secret_key.encode(), passcode.encode(), hashlib.sha256).hexdigest()

    app = Flask(__name__, static_folder=FRONTEND, static_url_path="")
    app.config.update(
        SECRET_KEY=secret_key,
        MAX_CONTENT_LENGTH=MAX_UPLOAD_MB * 1024 * 1024,
        PERMANENT_SESSION_LIFETIME=timedelta(days=365),
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("HTTPS_ONLY") == "1",
    )

    @app.get("/")
    def page():
        return app.send_static_file("index.html")

    @app.get("/healthz")
    def healthy():
        """For the host to check the app is up. Leaves the database asleep."""
        return "ok"

    @app.after_request
    def add_security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"  # other sites can't embed the page
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    @app.before_request
    def require_login():
        """Everything under /api needs the passcode, unless it's logging in."""
        if not request.path.startswith("/api/") or request.path == "/api/login":
            return
        if session.get("pass_id") == pass_id and "user_id" in session:
            user_id = UUID(session["user_id"])
            with connect() as conn:
                if store.user_exists(conn, user_id):
                    g.user_id = user_id
                    return
        abort(401, "Enter the passcode to use DocMind.")

    @app.post("/api/login")
    def login():
        body = request.get_json(silent=True)
        given = body.get("passcode") if isinstance(body, dict) else None
        right = isinstance(given, str) and hmac.compare_digest(given.encode(errors="replace"),
                                                              passcode.encode())
        message = "Too many wrong passcodes. Try again in 15 minutes."
        with connect() as conn:
            if right:
                limits.check_events(conn, "wrong_passcode", limits.WRONG_PASSCODES, message)
                # Someone returning after the passcode changed keeps their documents.
                user_id = UUID(session["user_id"]) if "user_id" in session else None
                if not user_id or not store.user_exists(conn, user_id):
                    user_id = store.create_user(conn)
            else:
                limits.count_event(conn, "wrong_passcode", limits.WRONG_PASSCODES, message)
        if not right:
            abort(403, "That passcode isn't right.")
        session.permanent = True
        session["user_id"] = str(user_id)
        session["pass_id"] = pass_id
        return "", 204

    @app.post("/api/documents")
    def upload():
        file = request.files.get("file")
        if file is None or not file.filename:
            abort(400, "Choose a PDF to upload.")
        data = file.read()
        with connect() as conn:  # counted even if the file turns out to be unusable
            limits.count_event(conn, "upload", limits.UPLOADS,
                               "You've uploaded a lot this hour. Try again later.", g.user_id)
        # One transaction for the whole upload: an error anywhere in this block undoes
        # everything, so a document is never half saved.
        with _UPLOADING, connect() as conn, conn.transaction():
            doc, created = store.create_document(conn, g.user_id, _clean_name(file.filename),
                                                 data)
            if created:
                doc = store.save_pages(conn, g.user_id, doc["id"], read_pdf(data, MAX_PAGES))
                limits.check_storage(conn, g.user_id, max_storage_mb)
        # Only reached once the database has confirmed the save.
        return jsonify(document=_document_json(doc), created=created), 201 if created else 200

    @app.get("/api/documents")
    def list_documents():
        with connect() as conn:
            docs = store.list_documents(conn, g.user_id)
        return jsonify(documents=[_document_json(d) for d in docs])

    @app.get("/api/documents/<uuid:document_id>")
    def get_document(document_id: UUID):
        with connect() as conn:
            doc = store.get_document(conn, g.user_id, document_id)
        if doc is None:
            abort(404, "Document not found.")
        return jsonify(document=_document_json(doc))

    @app.get("/api/documents/<uuid:document_id>/file")
    def get_file(document_id: UUID):
        with connect() as conn:
            data = store.get_file(conn, g.user_id, document_id)
        if data is None:
            abort(404, "Document not found.")
        response = send_file(BytesIO(data), mimetype="application/pdf")
        response.headers["Cache-Control"] = "private, no-store"
        return response

    @app.delete("/api/documents/<uuid:document_id>")
    def delete_document(document_id: UUID):
        with connect() as conn:
            deleted = store.delete_document(conn, g.user_id, document_id)
        if not deleted:
            abort(404, "Document not found.")
        return "", 204

    @app.post("/api/questions")
    def ask():
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            abort(400, "Send the question as JSON.")
        question = body.get("question")
        question = _clean_text(question) if isinstance(question, str) else ""
        if not question:
            abort(400, "Type a question first.")
        if len(question) > MAX_QUESTION_CHARS:
            abort(400, f"Keep the question under {MAX_QUESTION_CHARS} characters.")
        method = body.get("method", "hybrid")
        if method not in search.METHODS:
            abort(400, f"The search method must be one of: {', '.join(search.METHODS)}.")

        with connect() as conn:
            ready = [d["id"] for d in store.list_documents(conn, g.user_id)
                     if d["status"] == "ready"]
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

        with connect() as conn:
            limits.count_event(conn, "question", limits.QUESTIONS,
                               "You've asked a lot this hour. Try again later.", g.user_id)
        question_id = answering.ask(connect, ai, g.user_id, ready, question, method)
        with connect() as conn:
            [row] = store.list_questions(conn, g.user_id, question_id)
        return jsonify(_question_json(row)), 201

    @app.get("/api/questions")
    def list_questions():
        with connect() as conn:
            rows = store.list_questions(conn, g.user_id)
        return jsonify(questions=[_question_json(r) for r in rows])

    @app.errorhandler(AIError)
    def ai_failed(e):
        app.logger.error("AI error: %s (%r)", e, e.__cause__)
        return jsonify(error=str(e)), 502

    @app.errorhandler(BudgetError)
    @app.errorhandler(LimitError)
    def limit_reached(e):
        return jsonify(error=str(e)), 429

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


def _clean_name(filename: str) -> str:
    """A name safe to store and show. It is never used as a path."""
    name = re.split(r"[/\\]", filename)[-1]
    name = "".join(c for c in name if c.isprintable()).strip()
    return name[:200] or "document.pdf"


def _clean_text(text: str) -> str:
    """Without the two kinds of character Postgres can't store."""
    return text.replace("\x00", "").encode(errors="ignore").decode().strip()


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
