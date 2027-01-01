"""Tests for the passcode, the usage limits and the spending cap."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from io import BytesIO

import pytest

from docmind import db, limits
from docmind.ai import AIError
from docmind.api import create_app
from docmind.budget import Budget, BudgetError, cost, monthly_limit
from pdfs import make_pdf
from test_answers import FakeAI, openai_that_replies, reply

PASSCODE = "test-passcode"


@pytest.fixture(autouse=True)
def clean_up(test_url):
    yield
    with db.connect(test_url) as conn:
        for table in ("users", "rate_events", "api_usage"):
            conn.execute(f"DELETE FROM {table}")


@pytest.fixture
def app(test_url):
    return create_app(test_url, secret_key="test", passcode=PASSCODE, ai=FakeAI())


def log_in(client, passcode=PASSCODE):
    return client.post("/api/login", json={"passcode": passcode})


def upload(client, text="Words on a page.", pages=1):
    data = make_pdf(*[[text]] * pages)
    return client.post("/api/documents", data={"file": (BytesIO(data), "a.pdf")})


# ── Passcode ────────────────────────────────────────────────────────────────

def test_every_api_address_needs_the_passcode(app):
    client = app.test_client()
    some_id = "00000000-0000-0000-0000-000000000000"
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.rule.startswith("/api/") and rule.rule != "/api/login":
            url = rule.rule.replace("<uuid:document_id>", some_id)
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                assert client.open(url, method=method).status_code == 401, (method, url)
                checked += 1
    assert checked >= 7


@pytest.mark.parametrize("body", [{"passcode": "wrong"}, {"passcode": ""}, {"passcode": None},
                                  {"passcode": "é"}, {"passcode": "\ud800"}, {}, []])
def test_wrong_passcode_is_refused(app, test_url, body):
    client = app.test_client()
    assert client.post("/api/login", json=body).status_code == 403
    assert client.get("/api/documents").status_code == 401
    with db.connect(test_url) as conn:
        assert conn.execute("SELECT count(*) AS n FROM users").fetchone()["n"] == 0


def test_guessing_is_stopped_but_people_already_in_carry_on(app, monkeypatch):
    monkeypatch.setattr(limits, "WRONG_PASSCODES", (3, 15))
    inside, guesser = app.test_client(), app.test_client()
    log_in(inside)
    assert [log_in(guesser, "wrong").status_code for _ in range(4)] == [403, 403, 403, 429]
    assert log_in(guesser).status_code == 429  # even the right one, or guessing would work
    assert inside.get("/api/documents").status_code == 200


def test_changing_the_passcode_logs_everyone_out_but_keeps_their_documents(app, test_url):
    client = app.test_client()
    log_in(client)
    upload(client)
    changed = create_app(test_url, secret_key="test", passcode="a-new-passcode",
                         ai=FakeAI()).test_client()
    changed.set_cookie("session", client.get_cookie("session").value)
    assert changed.get("/api/documents").status_code == 401
    assert log_in(changed, "a-new-passcode").status_code == 204
    assert len(changed.get("/api/documents").json["documents"]) == 1


@pytest.mark.parametrize("passcode", ["", "short"])
def test_wont_start_without_a_proper_passcode(monkeypatch, passcode):
    monkeypatch.setenv("PASSCODE", passcode)
    with pytest.raises(RuntimeError, match="PASSCODE"):
        create_app("postgresql://unused", secret_key="test")


# ── Upload and question limits ──────────────────────────────────────────────

def test_too_many_uploads_or_questions(app, monkeypatch):
    monkeypatch.setattr(limits, "UPLOADS", (2, 60))
    monkeypatch.setattr(limits, "QUESTIONS", (1, 60))
    client, other = app.test_client(), app.test_client()
    log_in(client), log_in(other)
    assert [upload(client, t).status_code for t in ("one", "two", "three")] == [201, 201, 429]
    asked = [client.post("/api/questions", json={"question": "Why?"}).status_code for _ in "ab"]
    assert asked == [201, 429]
    assert upload(other).status_code == 201  # limits are per person


def test_old_events_stop_counting(conn):
    conn.execute("INSERT INTO rate_events (kind, created_at) VALUES ('x', now() - interval '61 min')")
    limits.count_event(conn, "x", (1, 60), "Too many.")
    with pytest.raises(limits.LimitError, match="Too many"):
        limits.count_event(conn, "x", (1, 60), "Too many.")


def test_too_many_documents(app, monkeypatch):
    monkeypatch.setattr(limits, "MAX_DOCUMENTS", 1)
    client = app.test_client()
    log_in(client)
    first = upload(client, "one").json["document"]
    refused = upload(client, "two")
    assert refused.status_code == 429 and "Delete one first" in refused.json["error"]
    assert client.get("/api/documents").json["documents"] == [first]


def test_storage_full(monkeypatch, test_url):
    monkeypatch.setenv("MAX_STORAGE_MB", "0")
    client = create_app(test_url, secret_key="test", passcode=PASSCODE, ai=FakeAI()).test_client()
    log_in(client)
    refused = upload(client)
    assert refused.status_code == 429 and "storage is full" in refused.json["error"]
    assert client.get("/api/documents").json["documents"] == []


def test_too_many_pages(app, monkeypatch):
    monkeypatch.setattr("docmind.api.MAX_PAGES", 2)
    client = app.test_client()
    log_in(client)
    assert upload(client, pages=2).status_code == 201
    refused = upload(client, pages=3)
    assert refused.status_code == 422 and "3 pages. The limit is 2" in refused.json["error"]


# ── Spending cap ────────────────────────────────────────────────────────────

@pytest.fixture
def budget(test_url):
    return Budget(lambda: db.connect(test_url), Decimal("0.01"))


EMBEDDED = {"object": "list", "model": "m", "usage": {"prompt_tokens": 1000, "total_tokens": 1000},
            "data": [{"object": "embedding", "index": 0, "embedding": [0.1]}]}


def test_cost():
    assert cost("gpt-6-luna", 1_000_000, 1_000_000) == Decimal("1.25")
    assert cost("text-embedding-3-small", 1_000_000, 0) == Decimal("0.02")


def test_real_cost_is_recorded_for_both_kinds_of_call(budget):
    openai_that_replies(200, EMBEDDED, budget=budget).embed(["hi"])
    assert budget.spent() == Decimal("0.00002")
    body = reply('{"found": false, "parts": []}') | {"usage": {
        "input_tokens": 1000, "output_tokens": 100, "total_tokens": 1100,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens_details": {"reasoning_tokens": 0}}}
    openai_that_replies(200, body, budget=budget).answer("Why?", ["one"])
    assert budget.spent() == Decimal("0.00002") + Decimal("0.00035")


def test_call_is_never_made_once_the_limit_is_reached(test_url):
    seen = []
    empty = Budget(lambda: db.connect(test_url), Decimal("0.004"))
    ai = openai_that_replies(200, reply('{"found": false, "parts": []}'), seen, empty)
    with pytest.raises(BudgetError, match="spending limit"):
        ai.answer("Why?", ["one"])
    assert seen == [] and empty.spent() == 0


def test_a_call_with_an_unknown_cost_counts_at_its_highest(budget):
    with pytest.raises(AIError):
        openai_that_replies(500, {}, budget=budget).embed(["hi"])
    assert budget.spent() == cost("text-embedding-3-small", 1002, 0)


def test_a_refused_call_is_free(budget):
    with pytest.raises(AIError):
        openai_that_replies(401, {}, budget=budget).embed(["hi"])
    assert budget.spent() == 0


def test_calls_at_the_same_moment_cannot_overspend(budget):
    each = cost("gpt-6-luna", 0, 3000)  # three fit in $0.01, a fourth doesn't

    def call(_):
        try:
            with budget.spend("gpt-6-luna", 0, 3000):
                return True
        except BudgetError:
            return False

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(call, range(8))) == 3
    assert budget.spent() == 3 * each


def test_last_months_spending_doesnt_count(budget, test_url):
    with db.connect(test_url) as conn:
        conn.execute("INSERT INTO api_usage (model, cost_usd, created_at)"
                     " VALUES ('m', 99, date_trunc('month', now()) - interval '1 day')")
    assert budget.spent() == 0


def test_model_without_a_price_is_refused(budget):
    with pytest.raises(BudgetError, match="price of mystery"):
        with budget.spend("mystery", 1):
            pass


def test_people_are_told_when_the_limit_is_reached(test_url):
    ai = FakeAI()
    ai.error = BudgetError("DocMind has reached its spending limit.")
    client = create_app(test_url, secret_key="test", passcode=PASSCODE, ai=ai).test_client()
    log_in(client)
    upload(client)
    response = client.post("/api/questions", json={"question": "Words?"})
    assert response.status_code == 429 and "spending limit" in response.json["error"]


@pytest.mark.parametrize("value, limit", [("", 5), ("2.50", Decimal("2.5")), ("0", 0)])
def test_monthly_limit(monkeypatch, value, limit):
    monkeypatch.setenv("MONTHLY_BUDGET_USD", value)
    assert monthly_limit() == limit


@pytest.mark.parametrize("value", ["five", "-1", "nan", "inf"])
def test_bad_monthly_limit_stops_the_app(monkeypatch, value):
    monkeypatch.setenv("MONTHLY_BUDGET_USD", value)
    with pytest.raises(RuntimeError, match="MONTHLY_BUDGET_USD"):
        monthly_limit()


# ── Running online ──────────────────────────────────────────────────────────

def test_too_many_pages_in_total(app, monkeypatch):
    monkeypatch.setattr(limits, "MAX_TOTAL_PAGES", 3)
    client = app.test_client()
    log_in(client)
    assert upload(client, "one", pages=2).status_code == 201
    refused = upload(client, "two", pages=2)
    assert refused.status_code == 429 and "3 pages in total" in refused.json["error"]
    assert len(client.get("/api/documents").json["documents"]) == 1


def test_health_check_needs_no_passcode_or_database():
    app = create_app("postgresql://x:x@127.0.0.1:1/x", secret_key="test", passcode=PASSCODE,
                     ai=FakeAI())
    assert app.test_client().get("/healthz").data == b"ok"


def test_serves_the_page_with_security_headers(test_url, tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("the page")
    monkeypatch.setattr("docmind.api.FRONTEND", tmp_path)
    client = create_app(test_url, secret_key="test", passcode=PASSCODE, ai=FakeAI()).test_client()
    response = client.get("/")
    assert response.data == b"the page"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert client.get("/../.env").status_code == 404


@pytest.mark.parametrize("https_only", ["1", ""])
def test_cookie_is_https_only_online(test_url, monkeypatch, https_only):
    monkeypatch.setenv("HTTPS_ONLY", https_only)
    app = create_app(test_url, secret_key="test", passcode=PASSCODE, ai=FakeAI())
    cookie = log_in(app.test_client()).headers["Set-Cookie"]
    assert ("Secure" in cookie) == bool(https_only) and "HttpOnly" in cookie
