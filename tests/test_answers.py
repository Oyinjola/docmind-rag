"""Tests for search, cited answers and OpenAI errors. None of them call OpenAI."""

import json
from contextlib import contextmanager
from io import BytesIO

import httpx2
import openai
import pytest

from docmind import db
from docmind.ai import AIError, Citation, Draft, OpenAIClient, Part
from docmind.answering import NOT_FOUND, find_quote
from docmind.api import create_app
from pdfs import make_pdf

BIOLOGY = make_pdf(["Cells make energy. Mitochondria produce most of", "the ATP a cell needs."],
                   ["Plants turn sunlight into sugar."])
HISTORY = make_pdf(["The printing press spread quickly across Europe."])
TOPICS = ("cell", "plant", "press")


class FakeAI:
    """Stands in for OpenAI. "Embeds" by topic, and returns whatever draft it's given."""
    answer_model = "fake-model"

    def __init__(self):
        self.draft = Draft(found=False, parts=[])
        self.error = None
        self.embedded, self.sources = [], None

    def embed(self, texts):
        self.embedded += texts
        return [[float(t in text.lower()) for t in TOPICS] + [0.01] * 1533 for text in texts]

    def answer(self, question, sources):
        self.sources = sources
        if self.error:
            raise self.error
        return self.draft

    def will_say(self, *parts):
        """parts: (text, [(words in the source to cite, quote), ...])"""
        def answer(question, sources):
            self.sources = sources
            return Draft(found=True, parts=[
                Part(text=text, citations=[
                    Citation(source=next((i for i, s in enumerate(sources, 1) if find in s), 99),
                             quote=quote) for find, quote in cites])
                for text, cites in parts])
        self.answer = answer


@pytest.fixture
def ai():
    return FakeAI()


@pytest.fixture
def app(test_url, ai):
    yield create_app(test_url, secret_key="test", passcode="test-passcode", ai=ai)
    with db.connect(test_url) as conn:
        conn.execute("DELETE FROM users")


@pytest.fixture
def client(app, visitor):
    return visitor(app)


def upload(client, data=BIOLOGY, name="biology.pdf"):
    response = client.post("/api/documents", data={"file": (BytesIO(data), name)})
    return response.json["document"]["id"]


def ask(client, question="What makes ATP in a cell?", **extra):
    return client.post("/api/questions", json={"question": question, **extra})


# ── Answers and citations ───────────────────────────────────────────────────

def test_citation_points_at_the_exact_words(client, ai):
    doc = upload(client)
    quote = "Mitochondria produce most of the ATP a cell needs."
    ai.will_say(("Mitochondria make it.", [("Mitochondria", quote)]))
    response = ask(client)
    assert response.status_code == 201
    body = response.json
    assert body["answer"] == "Mitochondria make it. [1]" and body["found"] is True
    [c] = body["citations"]
    assert (c["marker"], c["document_id"], c["filename"], c["page_number"]) == \
        (1, doc, "biology.pdf", 1)
    assert " ".join(c["text"].split()) == quote
    # Two lines of text, and the first box starts after "Cells make energy."
    first, second = c["rects"]
    assert first[0] > 150 and second[0] == pytest.approx(72, abs=1.5)
    assert (c["page_width"], c["page_height"]) == (612, 792)


def test_markers_are_numbered_and_reused(client, ai):
    upload(client)
    cells, plants = ("Cells", "Cells make energy."), ("Plants", "Plants turn sunlight into sugar.")
    ai.will_say(("A.", [cells]), ("B.", [plants, cells]), ("C.", [cells, cells]))
    body = ask(client).json
    assert body["answer"] == "A. [1] B. [1] [2] C. [1]"
    assert [c["page_number"] for c in body["citations"]] == [1, 2]


def test_made_up_quote_is_never_shown(client, ai):
    upload(client)
    ai.will_say(("Claim.", [("Cells", "Cells are made of cheese.")]))
    [c] = ask(client).json["citations"]
    assert "cheese" not in c["text"] and c["text"].startswith("Cells make energy.")


def test_made_up_source_is_dropped(client, ai, test_url):
    upload(client)
    ai.will_say(("Good.", [("Cells", "Cells make energy.")]), ("Bad.", [("nowhere", "x")]))
    assert ask(client).json["answer"] == "Good. [1] Bad."
    ai.will_say(("Bad.", [("nowhere", "x")]))
    assert ask(client).status_code == 502  # no real source at all, so no answer


def test_brackets_from_the_document_dont_look_like_our_markers(client, ai):
    upload(client)
    ai.will_say(("Shown before [3], [4, 5].", [("Cells", "Cells make energy.")]))
    assert ask(client).json["answer"] == "Shown before. [1]"


def test_not_found_is_said_plainly(client):
    upload(client)
    body = ask(client, "Who won the cup?").json
    assert (body["answer"], body["found"], body["citations"]) == (NOT_FOUND, False, [])


def test_questions_are_saved_for_this_user_only(app, client, ai, visitor):
    upload(client)
    ai.will_say(("Yes.", [("Cells", "Cells make energy.")]))
    first, second = ask(client).json, ask(client, "Again?").json
    assert client.get("/api/questions").json["questions"] == [first, second]
    stranger = visitor(app)
    upload(stranger)
    assert stranger.get("/api/questions").json["questions"] == []


def test_failure_is_an_error_not_an_answer(client, ai):
    upload(client)
    ai.error = AIError("Couldn't reach OpenAI.")
    response = ask(client)
    assert response.status_code == 502 and response.json == {"error": "Couldn't reach OpenAI."}
    assert client.get("/api/questions").json["questions"] == []


@pytest.mark.parametrize("body, message", [
    ({"question": "  "}, "Type a question"), ({"question": 5}, "Type a question"),
    ({"question": "\x00\ud800"}, "Type a question"),
    ({"question": "x" * 501}, "under 500"), ({"question": "x", "method": "magic"}, "one of"),
    ({"question": "x", "document_ids": []}, "at least one"), ([], "JSON"),
])
def test_bad_questions_are_refused(client, body, message):
    upload(client)
    response = client.post("/api/questions", json=body)
    assert response.status_code == 400 and message in response.json["error"]


def test_asking_with_no_documents(client):
    assert "Upload a PDF" in ask(client).json["error"]


# ── Search ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("method", ["tfidf", "embedding", "hybrid"])
def test_each_method_puts_the_right_chunk_first(client, ai, method):
    upload(client)
    upload(client, HISTORY, "history.pdf")
    body = ask(client, "How did the printing press spread?", method=method).json
    assert body["method"] == method
    assert ai.sources[0].startswith("The printing press")


def test_tfidf_needs_no_embeddings(client, ai):
    upload(client)
    ask(client, method="tfidf")
    assert ai.embedded == []


def test_chunks_are_embedded_only_once(client, ai):
    upload(client)
    ask(client)
    assert len(ai.embedded) == 3  # two chunks and the question
    ask(client)
    assert len(ai.embedded) == 4  # just the question


def test_search_stays_inside_chosen_documents_and_this_user(app, client, ai, visitor):
    upload(client)
    history = upload(client, HISTORY, "history.pdf")
    ask(client, "cells and plants", document_ids=[history])
    assert len(ai.sources) == 1 and "printing" in ai.sources[0]
    stranger = visitor(app)
    upload(stranger, make_pdf(["Rocks are hard."]))
    for method in ("tfidf", "embedding", "hybrid"):
        ask(stranger, "rocks, cells and plants", method=method)
        assert [s.strip() for s in ai.sources] == ["Rocks are hard."]
    assert ask(stranger, document_ids=[history]).status_code == 404


@pytest.mark.parametrize("quote, expected", [
    ("makes  energy", "makes\nenergy"),
    ('"the cell\'s wall"', "the cell\u2019s wall"),
    ("cell", "cell"), ("ell", None), ("cell energy", None), ("", None),
])
def test_find_quote(quote, expected):
    text = "It makes\nenergy in the cell\u2019s wall."
    span = find_quote(text, quote)
    assert (text[slice(*span)] if span else None) == expected


# ── Talking to OpenAI ───────────────────────────────────────────────────────

class NoLimit:
    """A budget that allows everything. The real one is tested in test_limits.py."""
    @contextmanager
    def spend(self, *_):
        yield lambda *_: None


def openai_that_replies(status, body, seen=None, budget=None):
    def handle(request):
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx2.Response(status, json=body)
    return OpenAIClient(budget or NoLimit(), openai.OpenAI(
        api_key="test", max_retries=0,
        http_client=httpx2.Client(transport=httpx2.MockTransport(handle))))


def reply(text, status="completed"):
    return {"id": "r", "object": "response", "created_at": 0, "model": "m", "status": status,
            "output": [{"id": "o", "type": "message", "role": "assistant", "status": status,
                        "content": [{"type": "output_text", "text": text, "annotations": []}]}],
            "parallel_tool_calls": False, "tool_choice": "auto", "tools": []}


def test_answer_request_and_reply():
    seen = []
    good = '{"found": true, "parts": [{"text": "A.", "citations": [{"source": 1, "quote": "q"}]}]}'
    draft = openai_that_replies(200, reply(good), seen).answer("Why?", ["one", "two"])
    assert draft.parts[0].citations[0].quote == "q"
    [sent] = seen
    assert "[Source 2]\ntwo" in sent["input"] and sent["input"].endswith("Question: Why?")
    assert sent["store"] is False and sent["max_output_tokens"] == 4000


def test_cut_off_reply_is_an_error():
    with pytest.raises(AIError, match="incomplete"):
        openai_that_replies(200, reply('{"found": true, "par', "incomplete")).answer("Why?", ["one"])


@pytest.mark.parametrize("status, code, message", [
    (401, "invalid_api_key", "rejected the API key"), (429, "insufficient_quota", "out of credit"),
    (429, "rate_limit_exceeded", "too many requests"), (404, "model_not_found", "ANSWER_MODEL"),
    (500, None, "had a problem"),
])
def test_openai_errors_get_a_clear_message(status, code, message):
    ai = openai_that_replies(status, {"error": {"message": "x", "code": code}})
    with pytest.raises(AIError, match=message):
        ai.embed(["text"])


def test_missing_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    with pytest.raises(AIError, match="isn't set up"):
        OpenAIClient(NoLimit()).embed(["text"])
