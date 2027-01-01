"""Answer a question from the user's documents, with checked citations."""

import re
from collections.abc import Callable
from contextlib import AbstractContextManager
from uuid import UUID

import psycopg

from docmind import search, store
from docmind.ai import AIError, Draft
from docmind.pdf import highlight_rects, read_pdf_page

TOP_K = 8
EMBED_BATCH = 100
NOT_FOUND = "I couldn't find that in your documents."

Connect = Callable[[], AbstractContextManager[psycopg.Connection]]


def ask(connect: Connect, ai, user_id: UUID, document_ids: list[UUID], question: str,
        method: str) -> UUID:
    """Search, write an answer, check its citations and save it. Returns the question's id.

    Nothing is saved if OpenAI fails. The database isn't kept waiting while OpenAI works.
    """
    vector = None
    if method != "tfidf":
        _embed_new_chunks(connect, ai, user_id, document_ids)
        [vector] = ai.embed([question])
    with connect() as conn:
        chunks = search.search(conn, user_id, document_ids, question, method, TOP_K, vector)

    draft = ai.answer(question, [c["text"] for c in chunks]) if chunks else None
    with connect() as conn:
        text, passages = NOT_FOUND, []
        if draft and draft.found:
            text, passages = _check(conn, user_id, draft, chunks)
        return store.save_answer(conn, user_id, document_ids, question, text,
                                 ai.answer_model, method, passages)


def _embed_new_chunks(connect: Connect, ai, user_id: UUID, document_ids: list[UUID]) -> None:
    """Each chunk is embedded once, the first time a question needs it."""
    with connect() as conn:
        missing = search.chunks_without_embeddings(conn, user_id, document_ids)
    # Saved in batches to use little memory, and so a failure keeps what's done.
    for i in range(0, len(missing), EMBED_BATCH):
        batch = missing[i:i + EMBED_BATCH]
        vectors = ai.embed([c["text"] for c in batch])
        with connect() as conn:
            search.save_embeddings(conn, [c["id"] for c in batch], vectors)


def _check(conn, user_id: UUID, draft: Draft, chunks: list[dict]) -> tuple[str, list[dict]]:
    """Turn the model's draft into text with [1] markers, and the passage for each.

    A source number that doesn't exist is dropped. A quote that isn't really in its
    source is never shown as one: the citation points at the whole chunk instead.
    """
    passages: list[dict] = []
    keys: list[tuple] = []
    sentences = []
    for part in draft.parts:
        # Papers contain their own [3], which must not look like one of our markers.
        text = re.sub(r"[\s,]*\[(?:source\s*)?\d+(?:\s*,\s*\d+)*\]", "", part.text, flags=re.I).strip()
        if not text:
            continue
        markers = []
        for citation in part.citations:
            if not 1 <= citation.source <= len(chunks):
                continue
            chunk = chunks[citation.source - 1]
            start, end = find_quote(chunk["text"], citation.quote) or (0, len(chunk["text"]))
            start, end = chunk["char_start"] + start, chunk["char_start"] + end
            key = (chunk["document_id"], chunk["page_number"], start, end)
            if key not in keys:
                keys.append(key)
                passages.append(_passage(conn, user_id, chunk, start, end))
            marker = keys.index(key) + 1
            if marker not in markers:
                markers.append(marker)
        sentences.append(text + "".join(f" [{m}]" for m in sorted(markers)))
    if not passages:
        raise AIError("The answer came back without any sources, so it isn't shown."
                      " Please try again.")
    return " ".join(sentences), passages


def _passage(conn, user_id: UUID, chunk: dict, start: int, end: int) -> dict:
    passage = {"document_id": chunk["document_id"], "page_number": chunk["page_number"],
               "char_start": start, "char_end": end,
               "text": chunk["text"][start - chunk["char_start"]:end - chunk["char_start"]],
               "rects": chunk["rects"]}
    if (start, end) != (chunk["char_start"], chunk["char_end"]):
        # Chunks only store a box per line, so go back to the PDF for the exact words.
        data = store.get_file(conn, user_id, chunk["document_id"])
        page = read_pdf_page(data, chunk["page_number"])
        if page.text[start:end] == passage["text"]:
            passage["rects"] = highlight_rects(page.boxes[start:end])
        else:  # a newer PDF reader split the text differently; use the whole chunk
            passage.update(char_start=chunk["char_start"], char_end=chunk["char_end"],
                           text=chunk["text"])
    return passage


_SAME = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
                       "\u2013": "-", "\u2014": "-", "\u2010": "-", "\u2011": "-"})


def find_quote(text: str, quote: str) -> tuple[int, int] | None:
    """Where quote sits in text, ignoring line breaks and curly versus straight quotes.
    None if it isn't there word for word."""
    words = quote.translate(_SAME).strip().strip('"').split()
    if not words:
        return None
    pattern = r"\s+".join(re.escape(w) for w in words)
    # Every replacement is one character for one, so positions still line up.
    match = re.search(rf"(?<!\w){pattern}(?!\w)", text.translate(_SAME))
    return match.span() if match else None
