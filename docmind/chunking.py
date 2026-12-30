"""Split page text into chunks, remembering where each one came from.

rag_engine.chunk_text joins sentences back together, which loses their position.
Here a chunk is always an exact slice: chunk.text == page_text[chunk.start:chunk.end].
"""

import re
from dataclasses import dataclass

# Smaller than the old 400 words, which would highlight most of a page.
MAX_WORDS = 120
OVERLAP_WORDS = 25


@dataclass
class Chunk:
    start: int
    end: int  # not included
    text: str


def chunk_page(text: str, max_words: int = MAX_WORDS,
               overlap_words: int = OVERLAP_WORDS) -> list[Chunk]:
    """Group whole sentences into chunks of up to max_words. Each chunk repeats up
    to overlap_words of whole sentences from the end of the one before."""
    pieces = _sentences(text, max_words)
    chunks = []
    first = 0
    while first < len(pieces):
        last, words = first, pieces[first][2]
        while last + 1 < len(pieces) and words + pieces[last + 1][2] <= max_words:
            last += 1
            words += pieces[last][2]
        start, end = pieces[first][0], pieces[last][1]
        chunks.append(Chunk(start, end, text[start:end]))
        if last + 1 == len(pieces):
            break
        # Step back over whole sentences, as long as the next one still fits.
        room = min(overlap_words, max_words - pieces[last + 1][2])
        next_first, repeated = last + 1, 0
        while next_first - 1 > first and repeated + pieces[next_first - 1][2] <= room:
            next_first -= 1
            repeated += pieces[next_first][2]
        first = next_first
    return chunks


def _sentences(text: str, max_words: int) -> list[tuple[int, int, int]]:
    """(start, end, word count) of each sentence. Very long ones are cut up."""
    pieces = []
    start = 0
    ends = [m.start() for m in re.finditer(r"(?<=[.!?])\s+", text)] + [len(text)]
    for end in ends:
        words = [(start + m.start(), start + m.end())
                 for m in re.finditer(r"\S+", text[start:end])]
        for i in range(0, len(words), max_words):
            part = words[i:i + max_words]
            pieces.append((part[0][0], part[-1][1], len(part)))
        start = end
    return pieces
