"""Chunking (MBD §9.7, simplified for slice 1; see specs/ingestion.md).

Structure-aware: Markdown headings give each block a section path. Blocks are packed into chunks of about `size`
tokens inside one (section, page); a chunk never crosses a section or page boundary. Large blocks are split at
sentence boundaries. Each chunk after the first in a group starts with the last sentences of the previous one
(overlap). A short last chunk is merged into the one before it.
Tokens are estimated as words * 1.3 until a real tokenizer is added with the real providers.
"""

import math
import re
from dataclasses import dataclass

from .parse import Page

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


MAX_CHUNK_CHARS = 4000  # a hard cap, so text without spaces (CJK, base64, minified data) cannot make a huge chunk


def count_tokens(text: str) -> int:
    """Words x 1.3, but never less than characters / 4, so text with no spaces still counts as long."""
    return math.ceil(max(len(text.split()) * 1.3, len(text) / 4))


@dataclass(frozen=True)
class Chunk:
    seq: int
    content: str
    heading: str  # "<title> > <section path>", the contextual header
    section_path: tuple[str, ...]
    page_from: int | None
    page_to: int | None
    tokens: int


def _blocks(page: Page) -> list[tuple[tuple[str, ...], str]]:
    """(section path, paragraph text) in reading order. Heading lines are not text blocks."""
    out: list[tuple[tuple[str, ...], str]] = []
    path: list[str] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append((tuple(path), " ".join(para).strip()))
            para.clear()

    for line in page.text.splitlines():
        m = _HEADING.match(line.strip())
        if m:
            flush()
            level = len(m.group(1))
            path = [*path[: level - 1], m.group(2)]
        elif line.strip():
            para.append(line.strip())
        else:
            flush()
    flush()
    return out


def _split_large(text: str, size: int) -> list[str]:
    """Splits one block at sentence boundaries into pieces of at most `size` tokens (words as a last resort)."""
    pieces: list[str] = []
    current: list[str] = []
    for sentence in _SENTENCE.split(text):
        units = sentence.split() if count_tokens(sentence) > size else [sentence]
        # A single "word" longer than the cap (no spaces at all) is cut into fixed slices.
        units = [u[i : i + MAX_CHUNK_CHARS] for u in units for i in range(0, max(len(u), 1), MAX_CHUNK_CHARS)]
        for unit in units:
            if current and count_tokens(" ".join([*current, unit])) > size:
                pieces.append(" ".join(current))
                current = []
            current.append(unit)
    if current:
        pieces.append(" ".join(current))
    return pieces


def _tail(text: str, overlap: int) -> str:
    """The last whole sentences of `text` that fit in `overlap` tokens."""
    taken: list[str] = []
    for sentence in reversed(_SENTENCE.split(text)):
        if count_tokens(" ".join([sentence, *taken])) > overlap:
            break
        taken.insert(0, sentence)
    return " ".join(taken)


def chunk_document(
    title: str, pages: list[Page], *, size: int = 512, overlap: int = 64, min_tokens: int = 50
) -> list[Chunk]:
    chunks: list[Chunk] = []
    for page in pages:
        groups: dict[tuple[str, ...], list[str]] = {}
        for path, text in _blocks(page):
            groups.setdefault(path, []).extend(_split_large(text, size) if count_tokens(text) > size else [text])
        for path, blocks in groups.items():
            packed: list[str] = []
            current: list[str] = []
            for block in blocks:
                if current and count_tokens("\n\n".join([*current, block])) > size:
                    packed.append("\n\n".join(current))
                    current = []
                current.append(block)
            if current:
                packed.append("\n\n".join(current))
            if len(packed) > 1 and count_tokens(packed[-1]) < min_tokens:
                packed[-2] = f"{packed[-2]}\n\n{packed.pop()}"
            heading = " > ".join([title, *path])
            for i, text in enumerate(packed):
                if i > 0 and overlap:
                    prefix = _tail(packed[i - 1], overlap)
                    text = f"{prefix}\n\n{text}" if prefix else text
                chunks.append(Chunk(len(chunks), text, heading, path, page.number, page.number, count_tokens(text)))
    return chunks
