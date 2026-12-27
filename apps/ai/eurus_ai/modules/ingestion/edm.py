"""The document model every parser produces and the chunker reads (MBD §9.5.1, a subset; step 7 design, section 10).

A parser turns a file into a list of BLOCKS: a heading, a paragraph, a list item, a table, a code block. Each block
knows its page (PDF only) and its section path (the headings above it). The chunker never looks at the file format
again, so a new format needs a parser and nothing else.

Nothing here is stored: the model lives only inside the parse child, for the time one document takes.
"""

from dataclasses import dataclass, field
from typing import Literal

BlockKind = Literal["heading", "paragraph", "list_item", "table", "code", "html"]


@dataclass
class Block:
    kind: BlockKind
    text: str  # cleaned text; a table as Markdown rows; code with its line breaks
    level: int = 0  # heading level 1-6 (headings only)
    page: int | None = None  # 1-based page (PDF); None for text and Markdown
    section_path: tuple[str, ...] = ()
    section_id: str | None = None  # "s3.2"-style id of the section, stable within the document
    header_rows: int = 0  # tables: how many leading rows are the header (repeated when a table is split)


@dataclass
class ParseResult:
    blocks: list[Block]
    page_count: int | None = None
    pages_with_text: int = 0
    pages_needing_ocr: list[int] = field(default_factory=list)  # images but no text layer: logged, partially indexed
    pages_unreadable: list[int] = field(default_factory=list)  # garbage glyphs: dropped, logged
    furniture_lines: int = 0  # page header and footer lines removed
    parser: str = ""  # e.g. "pdf/pypdfium2-5.15@1", "markdown/markdown-it-py@1", "text@1"
    warnings: list[str] = field(default_factory=list)  # processing-log codes, e.g. ING-PDF-PAGES-NEED-OCR


def section_ids(paths: list[tuple[str, ...]]) -> list[str | None]:
    """A stable id for each section path, numbered in document order: "s1", "s1.2", "s2" ... (None at the top).

    The id names the position in the outline, not the heading text, so two sections both called "Overview" stay apart.
    """
    counters: list[int] = []
    previous: tuple[str, ...] = ()
    ids: list[str | None] = []
    for path in paths:
        if path != previous:
            depth = len(path)
            # A new section at this depth: keep the counters above it, count one more at its own depth.
            common = 0
            while common < min(len(previous), depth) and previous[common] == path[common]:
                common += 1
            counters = counters[:depth]
            while len(counters) < depth:
                counters.append(0)
            for d in range(common, depth):
                counters[d] += 1
                for deeper in range(d + 1, depth):
                    counters[deeper] = 0
            previous = path
        ids.append("s" + ".".join(str(c) for c in counters[: len(path)]) if path else None)
    return ids
