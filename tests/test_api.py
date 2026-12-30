"""Tests for uploading documents through the web API."""

from io import BytesIO

import pytest

from docmind import db
from docmind.api import create_app
from pdfs import make_pdf

PDF = make_pdf(["Cells make energy.", "Mitochondria do this."], ["Plants use sunlight."])


@pytest.fixture
def app(test_url):
    yield create_app(test_url, secret_key="test")
    with db.connect(test_url) as conn:
        conn.execute("DELETE FROM users")


@pytest.fixture
def client(app):
    return app.test_client()


def upload(client, data=PDF, name="biology.pdf"):
    return client.post("/api/documents", data={"file": (BytesIO(data), name)})


def count(test_url, table):
    with db.connect(test_url) as conn:
        return conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()["n"]


def test_upload_saves_the_document(app, client):
    response = upload(client)
    assert response.status_code == 201
    doc = response.json["document"]
    assert (doc["filename"], doc["status"], doc["page_count"], doc["chunk_count"]) == \
        ("biology.pdf", "ready", 2, 2)
    assert client.get("/api/documents").json["documents"] == [doc]
    assert client.get(f"/api/documents/{doc['id']}").json["document"] == doc
    file = client.get(f"/api/documents/{doc['id']}/file")
    assert file.data == PDF and file.mimetype == "application/pdf"


def test_every_saved_chunk_matches_its_place_on_the_page(client, test_url):
    upload(client)
    with db.connect(test_url) as conn:
        rows = conn.execute(
            "SELECT c.*, p.text AS page_text, p.width, p.height FROM chunks c"
            " JOIN pages p USING (document_id, page_number) ORDER BY chunk_index").fetchall()
    assert [r["page_number"] for r in rows] == [1, 2]
    for r in rows:
        assert r["text"] == r["page_text"][r["char_start"]:r["char_end"]]
        for x0, y0, x1, y1 in r["rects"]:
            assert 0 <= x0 < x1 <= r["width"] and 0 <= y0 < y1 <= r["height"]


def test_pages_without_text_are_reported(client):
    doc = upload(client, make_pdf(["Words"], [])).json["document"]
    assert (doc["page_count"], doc["pages_without_text"]) == (2, 1)


def test_uploading_the_same_file_again_returns_the_first(client):
    first = upload(client)
    again = upload(client, name="copy.pdf")
    assert again.status_code == 200 and again.json["created"] is False
    assert again.json["document"] == first.json["document"]


def test_unusable_file_is_refused_and_nothing_is_saved(client, test_url):
    response = upload(client, b"not a pdf", "notes.pdf")
    assert response.status_code == 422 and "isn't a PDF" in response.json["error"]
    assert count(test_url, "documents") == count(test_url, "users") == 0


def test_missing_and_oversized_files(client):
    assert client.post("/api/documents").status_code == 400
    response = upload(client, b"%PDF-" + b"0" * (21 * 1024 * 1024))
    assert response.status_code == 413 and "20 MB" in response.json["error"]


def test_other_visitors_cannot_reach_your_documents(app, client):
    url = f"/api/documents/{upload(client).json['document']['id']}"
    stranger = app.test_client()
    upload(stranger, make_pdf(["Something else."]))
    assert len(stranger.get("/api/documents").json["documents"]) == 1
    assert stranger.get(url).status_code == 404
    assert stranger.get(url + "/file").status_code == 404
    assert stranger.delete(url).status_code == 404
    assert client.get(url).status_code == 200


def test_forged_cookie_is_ignored(app, client, test_url):
    upload(client)
    with db.connect(test_url) as conn:
        user = conn.execute("SELECT id FROM users").fetchone()["id"]
    forger = create_app(test_url, secret_key="wrong").test_client()
    with forger.session_transaction() as s:
        s["user_id"] = str(user)
    cookie = forger.get_cookie("session").value
    attacker = app.test_client()
    attacker.set_cookie("session", cookie)
    assert attacker.get("/api/documents").json["documents"] == []


def test_delete(client):
    url = f"/api/documents/{upload(client).json['document']['id']}"
    assert client.delete(url).status_code == 204
    assert client.get(url).status_code == 404


def test_documents_are_still_there_after_an_app_restart(client, test_url):
    upload(client)
    restarted = create_app(test_url, secret_key="test").test_client()
    restarted.set_cookie("session", client.get_cookie("session").value)
    assert len(restarted.get("/api/documents").json["documents"]) == 1


def test_never_reports_success_when_the_database_is_down():
    app = create_app("postgresql://x:x@127.0.0.1:1/x", secret_key="test")
    response = upload(app.test_client())
    assert response.status_code == 503 and "document" not in response.json


def test_old_cookie_after_a_database_reset_gets_a_new_user(client, test_url):
    upload(client)
    with db.connect(test_url) as conn:
        conn.execute("DELETE FROM users")
    assert client.get("/api/documents").json["documents"] == []
    assert upload(client).status_code == 201


@pytest.mark.parametrize("sent, saved", [
    ("C:\\Users\\me\\notes.pdf", "notes.pdf"), ("../../etc/x.pdf", "x.pdf"),
    ("résumé 日本.pdf", "résumé 日本.pdf"), ("a" * 500, "a" * 200),
])
def test_file_names_are_cleaned(client, sent, saved):
    assert upload(client, name=sent).json["document"]["filename"] == saved
