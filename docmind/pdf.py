"""Read a PDF: the text of each page, and where every character sits on it."""

import threading
from dataclasses import dataclass

import pypdfium2 as pdfium
import pypdfium2.raw as raw

# PDFium, the library that reads the PDF, can only do one thing at a time.
_LOCK = threading.Lock()

# PDFium puts this in place of a hyphen that splits a word across two lines.
_LINE_HYPHEN = 0x02

Box = tuple[float, float, float, float]  # x0, y0, x1, y1


class PdfError(Exception):
    """The PDF can't be used. The message is written for the person uploading."""


@dataclass
class Page:
    number: int              # first page is 1
    width: float             # PDF points, as the page is displayed
    height: float
    text: str
    boxes: list[Box | None]  # one per character of text; None for whitespace


def read_pdf(data: bytes, max_pages: int | None = None) -> list[Page]:
    """Read every page. Raises PdfError if the PDF can't be used."""
    if b"%PDF-" not in data[:1024]:
        raise PdfError("This file isn't a PDF.")
    with _LOCK:
        try:
            doc = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as e:
            if e.err_code == raw.FPDF_ERR_PASSWORD:
                raise PdfError("This PDF is password-protected. Remove the password"
                               " and upload it again.") from e
            raise PdfError("This PDF is damaged and can't be opened.") from e
        try:
            if max_pages and len(doc) > max_pages:
                raise PdfError(f"This PDF has {len(doc)} pages. The limit is {max_pages}.")
            pages = [_read_page(doc, i) for i in range(len(doc))]
        except pdfium.PdfiumError as e:
            raise PdfError("This PDF is damaged and can't be read.") from e
        finally:
            doc.close()
    if not any(page.text.strip() for page in pages):
        raise PdfError("No text found in this PDF. It may be a scan, which DocMind"
                       " can't read yet.")
    return pages


def read_pdf_page(data: bytes, number: int) -> Page:
    """Read one page of a PDF that read_pdf has already accepted."""
    with _LOCK:
        doc = pdfium.PdfDocument(data)
        try:
            return _read_page(doc, number - 1)
        finally:
            doc.close()


def _read_page(doc: pdfium.PdfDocument, index: int) -> Page:
    page = doc[index]
    textpage = page.get_textpage()
    try:
        width, height = page.get_size()
        chars, boxes = [], []
        for i in range(textpage.count_chars()):
            code = raw.FPDFText_GetUnicode(textpage.raw, i)
            char = _clean(code)
            if char is None:
                continue
            box = None
            if not char.isspace():
                box = _char_box(page, textpage, i, width, height)
                if box is None:
                    continue  # off the visible page, so it can't be highlighted
            chars.append(char)
            boxes.append(box)
        return Page(index + 1, width, height, "".join(chars), boxes)
    finally:
        textpage.close()
        page.close()


def _clean(code: int) -> str | None:
    """The character to keep, or None to drop it."""
    if code == _LINE_HYPHEN:
        return None  # joins "com-" and "pile" back into "compile"
    if code in (0x09, 0x0A):
        return chr(code)
    if code < 0x20 or 0x7F <= code < 0xA0 or 0xD800 <= code < 0xE000 or code > 0x10FFFF:
        return None  # control codes and broken characters Postgres can't store
    return chr(code)


def _char_box(page, textpage, i: int, width: float, height: float) -> Box | None:
    """Where a character appears, measured from the top left of the displayed page."""
    rect = raw.FS_RECTF()
    if not raw.FPDFText_GetLooseCharBox(textpage.raw, i, rect):
        return None
    ax, ay = _to_display(page, rect.left, rect.top, width, height)
    bx, by = _to_display(page, rect.right, rect.bottom, width, height)
    x0, x1 = max(min(ax, bx), 0.0), min(max(ax, bx), width)
    y0, y1 = max(min(ay, by), 0.0), min(max(ay, by), height)
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def _to_display(page, x: float, y: float, width: float, height: float) -> tuple[float, float]:
    """PDFs measure from the bottom left, and pages can be rotated or cropped.
    PDFium works all of that out. It returns whole numbers, so we ask for the
    page at 100 times its size to keep two decimal places."""
    out_x, out_y = raw.c_int(), raw.c_int()
    raw.FPDF_PageToDevice(page.raw, 0, 0, round(width * 100), round(height * 100), 0,
                          x, y, out_x, out_y)
    return out_x.value / 100, out_y.value / 100


def highlight_rects(boxes: list[Box | None]) -> list[list[float]]:
    """Join character boxes into one box per line of text."""
    rects: list[list[float]] = []
    previous = None
    for box in boxes:
        if box is None:
            continue
        if previous and _same_line(previous, box):
            r = rects[-1]
            rects[-1] = [min(r[0], box[0]), min(r[1], box[1]),
                         max(r[2], box[2]), max(r[3], box[3])]
        else:
            rects.append(list(box))
        previous = box
    return rects


def _same_line(a: Box, b: Box) -> bool:
    """True if b carries on along a's line, rather than starting a new one."""
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    smaller = min(a[3] - a[1], b[3] - b[1])
    moved_back = b[2] < a[0]
    return overlap > smaller * 0.3 and not moved_back
