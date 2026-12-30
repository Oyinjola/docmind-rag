"""Small PDFs made on the spot, so tests don't need sample files."""

from io import BytesIO

from reportlab.lib.pagesizes import landscape, letter
from reportlab.pdfgen.canvas import Canvas


def make_pdf(*pages: list[str], rotate=0, crop=None, password=None) -> bytes:
    """One list of lines per page. Lines start 72 points in, 20 points apart."""
    out = BytesIO()
    # reportlab swaps width and height on sideways pages, so swap them first.
    size = landscape(letter) if rotate in (90, 270) else letter
    canvas = Canvas(out, pagesize=size, encrypt=password)
    for lines in pages:
        canvas.setPageRotation(rotate)
        if crop:
            canvas.setCropBox(crop)
        for i, line in enumerate(lines):
            canvas.drawString(72, 700 - 20 * i, line)
        canvas.showPage()
    canvas.save()
    return out.getvalue()
