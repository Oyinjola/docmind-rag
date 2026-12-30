"""Tests for reading PDFs and splitting them into chunks with exact positions."""

import pytest

from docmind.chunking import chunk_page
from docmind.pdf import PdfError, highlight_rects, read_pdf
from pdfs import make_pdf


def rects_for(page, words):
    start = page.text.index(words)
    return highlight_rects(page.boxes[start:start + len(words)])


def test_reads_each_page_with_one_box_per_character():
    pages = read_pdf(make_pdf(["First page."], ["Second page."]))
    assert [(p.number, p.text.strip()) for p in pages] == [(1, "First page."), (2, "Second page.")]
    for page in pages:
        assert len(page.boxes) == len(page.text)
        assert all((box is None) == char.isspace() for char, box in zip(page.text, page.boxes))


def test_highlight_lands_on_the_words():
    # Drawn 72 from the left with its baseline 700 from the bottom of a 792 page,
    # so 92 from the top.
    page = read_pdf(make_pdf(["Hello world"]))[0]
    [[x0, y0, x1, y1]] = rects_for(page, "Hello")
    assert x0 == pytest.approx(72, abs=1.5)
    assert y0 < 92 < y1 and y1 - y0 < 20
    [[x2, *_]] = rects_for(page, "world")
    assert x2 > x1


def test_highlight_has_one_box_per_line():
    page = read_pdf(make_pdf(["One line", "Two line"]))[0]
    first, second = highlight_rects(page.boxes)
    assert first[3] <= second[1] + 2


def test_highlight_on_a_cropped_page():
    page = read_pdf(make_pdf(["Hello"], crop=(50, 100, 600, 750)))[0]
    assert (page.width, page.height) == (550, 650)
    [[x0, y0, _, y1]] = rects_for(page, "Hello")
    assert x0 == pytest.approx(72 - 50, abs=1.5)
    assert y0 < 750 - 700 < y1


def test_highlight_on_a_rotated_page():
    page = read_pdf(make_pdf(["Hello"], rotate=90))[0]
    assert (page.width, page.height) == (792, 612)
    boxes = [b for b in page.boxes if b]
    # Turned clockwise: 700 up becomes 700 across, 72 across becomes 72 down.
    assert min(b[1] for b in boxes) == pytest.approx(72, abs=1.5)
    assert min(b[0] for b in boxes) < 700 < max(b[2] for b in boxes)


def test_text_outside_the_visible_page_is_ignored():
    page = read_pdf(make_pdf(["Hello", "Hidden"], crop=(0, 695, 612, 792)))[0]
    assert page.text.strip() == "Hello"


@pytest.mark.parametrize("data, message", [
    (b"just some text", "isn't a PDF"),
    (b"", "isn't a PDF"),
    (b"%PDF-1.4 broken", "damaged"),
    (make_pdf(["secret"], password="pw"), "password-protected"),
    (make_pdf([]), "No text found"),
])
def test_unusable_files_get_a_clear_message(data, message):
    with pytest.raises(PdfError, match=message):
        read_pdf(data)


# ── Chunks ──────────────────────────────────────────────────────────────────

SENTENCES = " \n".join(f"Sentence number {i} has seven words." for i in range(60))


def test_chunks_are_exact_slices_covering_every_word():
    chunks = chunk_page(SENTENCES)
    assert len(chunks) > 1
    covered = set()
    for c in chunks:
        assert c.text == SENTENCES[c.start:c.end] and c.text == c.text.strip()
        assert len(c.text.split()) <= 120
        covered.update(range(c.start, c.end))
    assert all(ch.isspace() for i, ch in enumerate(SENTENCES) if i not in covered)


def test_neighbouring_chunks_overlap_by_whole_sentences():
    chunks = chunk_page(SENTENCES)
    for a, b in zip(chunks, chunks[1:]):
        shared = SENTENCES[b.start:a.end]
        assert shared.startswith("Sentence") and 0 < len(shared.split()) <= 25


@pytest.mark.parametrize("text, count", [("", 0), (" \n ", 0), ("Short", 1), ("word " * 300, 3)])
def test_chunking_unusual_text(text, count):
    assert len(chunk_page(text)) == count


def test_long_sentence_after_short_ones_does_not_loop():
    text = "A b c. " * 5 + "word " * 119 + "end. Done."
    chunks = chunk_page(text)
    assert all(len(c.text.split()) <= 120 for c in chunks)
    assert chunks[-1].text.endswith("Done.")
