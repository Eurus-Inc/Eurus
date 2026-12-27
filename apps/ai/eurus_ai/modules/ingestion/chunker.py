"""Cutting a document into chunks: the MBD's `structure` strategy (§9.7; step 7 design, section 12; decision D-7l).

The rules, and why:
  1. A section (the blocks under one heading path) is cut on its own; a chunk never mixes two sections, so its
     contextual heading ("<title> > <section path>") is true for all of its text.
  2. The heading is embedded and indexed with the content, so a question that names the section finds the chunk. It
     is counted IN the size (heading plus content never passes `size` tokens) and may use at most a quarter of it; a
     longer path loses its outer parts first (the nearest headings matter most), then the title is cut.
  3. Blocks are packed greedily up to the size. A block too large on its own is split: prose at sentence ends, code at
     line ends, a table by row groups with its header rows repeated (and counted), anything without boundaries (a long
     base64 run, text in a script without spaces) at a hard character cap.
  4. A table that fits `table_max` tokens is one chunk of its own (kind "table"), even when it is small. A code block
     that is most of its section is its own chunk too (kind "code").
  5. A chunk smaller than `min_tokens` joins the chunk before it in the same section (or the next one), if the result
     still fits.
  6. Overlap: the last whole sentences of the previous chunk, up to `overlap` tokens, are repeated in front of the next
     chunk of the SAME section, so a sentence that answers a question is never only half in a chunk. Tables and code get
     none. `overlap_prefix_tokens` records how much was repeated, so later steps can remove the copy.
  7. A chunk may span pages inside one section (M8): it records the first and last page and where in its content each
     page starts, so a citation can say "pages 4-5".
  8. The same blocks and settings always give the same chunks (redelivered events must produce identical rows).

Character offsets (`char_start`, `char_end`) point into the document's cleaned text: the non-heading blocks joined by
blank lines. Every character of that text is in exactly one chunk's body, in order; only overlap copies repeat.
"""

import re
from dataclasses import dataclass, field

from . import tokens
from .edm import Block, ParseResult

CHUNKER_VERSION = "structure@1"
HEADING_SHARE = 4  # the heading may use at most size / 4 tokens
HARD_CHAR_CAP = 4000  # no chunk content longer than this, whatever the token estimate says


@dataclass(frozen=True, slots=True)
class ChunkSettings:
    size: int = 512
    overlap: int = 64
    min_tokens: int = 50
    table_max: int = 1024

    def as_dict(self) -> dict:
        return {"size": self.size, "overlap": self.overlap, "minTokens": self.min_tokens, "tableMax": self.table_max}


@dataclass
class Chunk:
    seq: int
    kind: str  # text | table | code
    heading: str
    content: str
    content_tokens: int  # of heading + content: what is embedded
    section_path: tuple[str, ...]
    section_id: str | None
    page_from: int | None
    page_to: int | None
    page_offsets: list[int] | None
    char_start: int
    char_end: int
    overlap_prefix_tokens: int = 0
    overlap_chars: int = 0

    def embedded_text(self) -> str:
        return f"{self.heading}\n\n{self.content}" if self.heading else self.content


@dataclass
class _Piece:
    text: str
    start: int  # offset in the document text
    page: int | None
    kind: str
    sep: str = "\n\n"  # what joins it to the piece before it in the same chunk
    # How many characters of the document text it stands for, when that differs from len(text): a table part that
    # repeats the header rows stands only for its own rows.
    span: int | None = None

    @property
    def end(self) -> int:
        return self.start + (len(self.text) if self.span is None else self.span)


@dataclass
class _Draft:
    kind: str
    pieces: list[_Piece] = field(default_factory=list)

    @property
    def body(self) -> str:
        out = ""
        for i, p in enumerate(self.pieces):
            out += (p.sep if i else "") + p.text
        return out


# ------------------------------------------------------------------------------------------------------ sentences

_ABBREVIATIONS = frozenset(
    {
        "e.g",
        "i.e",
        "dr",
        "no",
        "fig",
        "mr",
        "mrs",
        "ms",
        "vs",
        "etc",
        "inc",
        "st",
        "nr",
        "approx",
        "cf",
        "al",
        "p",
        "pp",
    }
)
_SENTENCE_END = re.compile(r"[.!?…][\"')\]]*(\s+)(?=[A-Z0-9\"'(\[])|[。！？]()")
_WORD_BEFORE = re.compile(r"([\w.]+)[.!?…][\"')\]]*$")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of each sentence in `text`, whitespace between sentences left out. A small rule set (D-7n)."""
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _SENTENCE_END.finditer(text):
        end = m.start(1) if m.group(1) is not None else m.end()
        before = _WORD_BEFORE.search(text[start:end])
        if before and before.group(1).lower().rstrip(".") in _ABBREVIATIONS:
            continue  # "e.g. The" is not the end of a sentence
        if end > start:
            spans.append((start, end))
        start = m.end()
    if start < len(text) and text[start:].strip():
        spans.append((start, len(text)))
    return spans


def _hard_split(text: str, max_chars: int) -> list[tuple[int, int]]:
    """Cuts text that has no usable boundary into pieces of at most `max_chars`, at a space when one is near."""
    spans = []
    start = 0
    while len(text) - start > max_chars:
        cut = text.rfind(" ", start + max_chars // 2, start + max_chars)
        cut = cut if cut > start else start + max_chars
        spans.append((start, cut))
        start = cut + 1 if cut < len(text) and text[cut] == " " else cut
    if start < len(text):
        spans.append((start, len(text)))
    return spans


# ------------------------------------------------------------------------------------------------------ language

# PostgreSQL's English stop words (the most frequent ones are enough for this test).
_STOP_WORDS = frozenset(
    "a about above after again against all am an and any are as at be because been before being below between both but"
    " by can did do does doing down during each few for from further had has have having he her here hers herself him"
    " himself his how i if in into is it its itself just me more most my myself no nor not now of off on once only or"
    " other our ours ourselves out over own same she should so some such than that the their theirs them themselves"
    " then there these they this those through to too under until up very was we were what when where which while who"
    " whom why will with you your yours yourself yourselves".split()
)
_WORDS = re.compile(r"[^\W\d_]+")


def fts_config_for(text: str) -> tuple[str, str | None]:
    """'english' (and language 'en') when the text reads as English by a stop-word test, else 'simple' (D-7r).

    Stemming English words helps keyword search ("policies" finds "policy"); stemming another language with English
    rules hurts it, so anything that is not clearly English gets the neutral 'simple' configuration.
    """
    words = [w.lower() for w in _WORDS.findall(text[:30_000])][:3000]
    if len(words) < 20:
        return "simple", None
    share = sum(1 for w in words if w in _STOP_WORDS) / len(words)
    return ("english", "en") if share >= 0.15 else ("simple", None)


# ------------------------------------------------------------------------------------------------------ the chunker


def contextual_heading(title: str, path: tuple[str, ...], budget_tokens: int) -> str:
    parts = list(path)
    title = title.strip()

    def render() -> str:
        return " > ".join([title, *parts] if title else parts)

    while parts and tokens.count(render()) > budget_tokens:
        parts.pop(0)
    text = render()
    if tokens.count(text) > budget_tokens:
        text = text[: tokens.chars_for(budget_tokens)].rstrip()
    return text


def chunk_document(parsed: ParseResult, title: str, settings: ChunkSettings) -> list[Chunk]:
    # The document text and each block's place in it.
    starts: list[int] = []
    offset = 0
    for b in parsed.blocks:
        if b.kind == "heading":
            starts.append(-1)
            continue
        starts.append(offset)
        offset += len(b.text) + 2

    chunks: list[Chunk] = []
    section: list[tuple[Block, int]] = []
    key: tuple | None = None
    for b, start in zip(parsed.blocks, starts, strict=True):
        if b.kind == "heading":
            continue
        k = (b.section_id, b.section_path)
        if key is not None and k != key and section:
            chunks.extend(_chunk_section(section, title, settings))
            section = []
        key = k
        section.append((b, start))
    if section:
        chunks.extend(_chunk_section(section, title, settings))
    for i, c in enumerate(chunks):
        c.seq = i
    return chunks


def _chunk_section(blocks: list[tuple[Block, int]], title: str, s: ChunkSettings) -> list[Chunk]:
    first = blocks[0][0]
    heading = contextual_heading(title, first.section_path, s.size // HEADING_SHARE)
    head_cost = tokens.count(heading + "\n\n") if heading else 0
    section_tokens = sum(tokens.count(b.text) for b, _ in blocks)

    def fits(body: str, limit: int) -> bool:
        return head_cost + tokens.count(body) <= limit and len(body) <= HARD_CHAR_CAP

    reserve = s.overlap + 1 if s.overlap else 0
    drafts: list[_Draft] = []
    current: _Draft | None = None

    def flush() -> None:
        nonlocal current
        if current is not None and current.pieces:
            drafts.append(current)
        current = None

    for block, start in blocks:
        kind = block.kind
        if kind == "table":
            flush()
            drafts.extend(_table_drafts(block, start, head_cost, s))
            continue
        if kind == "code" and tokens.count(block.text) * 2 > section_tokens:
            flush()
            for piece in _split(block, start, head_cost, s.size, "\n"):
                if current is not None and fits(current.body + "\n" + piece.text, s.size):
                    current.pieces.append(piece)
                else:
                    flush()
                    current = _Draft("code", [piece])
            flush()
            continue
        limit = s.size - (reserve if drafts or current else 0)
        for piece in _split(block, start, head_cost, limit, "\n" if kind == "code" else " "):
            if current is None:
                current = _Draft("text", [piece])
                continue
            candidate = current.body + piece.sep + piece.text
            if fits(candidate, s.size - (reserve if drafts else 0)):
                current.pieces.append(piece)
            else:
                flush()
                current = _Draft("text", [piece])
    flush()

    drafts = _merge_small(drafts, head_cost, s)
    return _finish(drafts, heading, first, head_cost, s)


def _split(block: Block, start: int, head_cost: int, limit: int, inner_sep: str) -> list[_Piece]:
    """The block as one piece if it fits, else its sentences (or lines), else hard-cut pieces."""
    budget_chars = min(HARD_CHAR_CAP, tokens.chars_for(max(1, limit - head_cost)))
    text = block.text
    if head_cost + tokens.count(text) <= limit and len(text) <= HARD_CHAR_CAP:
        return [_Piece(text, start, block.page, block.kind)]
    if block.kind == "code":
        spans = _line_spans(text)
    elif block.kind == "list_item":
        spans = [sp for line in _line_spans(text) for sp in _sentences_in(text, line)]
    else:
        spans = sentence_spans(text)
    pieces: list[_Piece] = []
    for a, b in spans:
        part = text[a:b]
        sub = [(a, b)] if len(part) <= budget_chars else [(a + x, a + y) for x, y in _hard_split(part, budget_chars)]
        for x, y in sub:
            if text[x:y].strip():
                pieces.append(_Piece(text[x:y], start + x, block.page, block.kind, sep=inner_sep))
    if pieces:
        pieces[0].sep = "\n\n"
    return pieces


def _line_spans(text: str) -> list[tuple[int, int]]:
    spans, pos = [], 0
    for line in text.split("\n"):
        if line.strip():
            spans.append((pos, pos + len(line)))
        pos += len(line) + 1
    return spans


def _sentences_in(text: str, span: tuple[int, int]) -> list[tuple[int, int]]:
    a, b = span
    return [(a + x, a + y) for x, y in sentence_spans(text[a:b])] or [span]


def _table_drafts(block: Block, start: int, head_cost: int, s: ChunkSettings) -> list[_Draft]:
    """A table whole if it fits `table_max`, else row groups with the header rows repeated (and counted)."""
    if head_cost + tokens.count(block.text) <= s.table_max and len(block.text) <= HARD_CHAR_CAP:
        return [_Draft("table", [_Piece(block.text, start, block.page, "table")])]
    lines = block.text.split("\n")
    header = lines[: block.header_rows]
    header_text = "\n".join(header)
    if header and head_cost + tokens.count(header_text) * 2 > s.table_max:
        # A header that would fill half of every part is not repeated: the parts would be mostly header.
        header, header_text = [], ""
    rows_start = len(header_text) + 1 if header else 0
    drafts: list[_Draft] = []
    group: list[str] = []
    group_start = rows_start
    pos = rows_start

    def emit(rows: list[str], at: int) -> None:
        body = "\n".join([*header, *rows])
        own = len("\n".join(rows))
        if not drafts and header:
            # The first part is where the header really is: it stands for the header and its rows.
            drafts.append(_Draft("table", [_Piece(body, start, block.page, "table", span=at + own)]))
        else:
            drafts.append(_Draft("table", [_Piece(body, start + at, block.page, "table", span=own)]))

    budget_chars = min(HARD_CHAR_CAP, tokens.chars_for(max(1, s.table_max - head_cost)))
    for line in lines[len(header) :]:
        candidate = "\n".join([*header, *group, line])
        if group and (head_cost + tokens.count(candidate) > s.table_max or len(candidate) > HARD_CHAR_CAP):
            emit(group, group_start)
            group, group_start = [], pos
        if not group and head_cost + tokens.count("\n".join([*header, line])) > s.table_max:
            # One row larger than a whole chunk: cut the row itself.
            room = max(1, budget_chars - len(header_text) - 1)
            for x, y in _hard_split(line, room):
                emit([line[x:y]], pos + x)
            pos += len(line) + 1
            group_start = pos
            continue
        group.append(line)
        pos += len(line) + 1
    if group:
        emit(group, group_start)
    return drafts


def _merge_small(drafts: list[_Draft], head_cost: int, s: ChunkSettings) -> list[_Draft]:
    out: list[_Draft] = []
    for d in drafts:
        small = d.kind == "text" and head_cost + tokens.count(d.body) < s.min_tokens
        if small and out and out[-1].kind == "text":
            merged = out[-1].body + "\n\n" + d.body
            if head_cost + tokens.count(merged) <= s.size and len(merged) <= HARD_CHAR_CAP:
                d.pieces[0].sep = "\n\n"
                out[-1].pieces.extend(d.pieces)
                continue
        out.append(d)
    # A small FIRST chunk joins the one after it.
    if len(out) >= 2 and out[0].kind == "text" and out[1].kind == "text":
        if head_cost + tokens.count(out[0].body) < s.min_tokens:
            merged = out[0].body + "\n\n" + out[1].body
            if head_cost + tokens.count(merged) <= s.size and len(merged) <= HARD_CHAR_CAP:
                out[1].pieces[0].sep = "\n\n"
                out[1].pieces = out[0].pieces + out[1].pieces
                out = out[1:]
    return out


def _tail_sentences(body: str, max_tokens: int) -> str:
    """The last whole sentences of `body`, at most `max_tokens` tokens (empty if even the last one is longer)."""
    spans = sentence_spans(body)
    chosen = ""
    for a, b in reversed(spans):
        candidate = body[a:b] + (" " + chosen if chosen else "")
        if tokens.count(candidate) > max_tokens:
            break
        chosen = candidate
    return chosen


def _finish(drafts: list[_Draft], heading: str, first: Block, head_cost: int, s: ChunkSettings) -> list[Chunk]:
    chunks: list[Chunk] = []
    previous_body: str | None = None
    previous_kind: str | None = None
    for d in drafts:
        body = d.body
        prefix = ""
        if s.overlap and d.kind == "text" and previous_kind == "text" and previous_body:
            prefix = _tail_sentences(previous_body, s.overlap)
            while prefix and (
                head_cost + tokens.count(prefix + "\n\n" + body) > s.size or len(prefix) + 2 + len(body) > HARD_CHAR_CAP
            ):
                # Drop sentences from the front of the copy until the chunk fits again.
                cut = prefix.find(". ")
                prefix = prefix[cut + 2 :] if cut >= 0 else ""
        content = f"{prefix}\n\n{body}" if prefix else body
        lead = len(prefix) + 2 if prefix else 0
        pages = [p.page for p in d.pieces if p.page is not None]
        offsets: list[int] | None = None
        if pages:
            # One offset per page of the range page_from..page_to, so offsets[i] is where page page_from + i starts.
            # A page with no text in this chunk (a scanned page between two text pages) starts where the next one does.
            starts: dict[int, int] = {}
            pos = lead
            for i, p in enumerate(d.pieces):
                if i:
                    pos += len(p.sep)
                if p.page is not None:
                    starts.setdefault(p.page, pos)
                pos += len(p.text)
            offsets = []
            for page in range(max(pages), min(pages) - 1, -1):
                offsets.append(starts.get(page, offsets[-1] if offsets else pos))
            offsets.reverse()
        last = d.pieces[-1]
        chunks.append(
            Chunk(
                seq=0,
                kind=d.kind,
                heading=heading,
                content=content,
                content_tokens=tokens.count(f"{heading}\n\n{content}" if heading else content),
                section_path=first.section_path,
                section_id=first.section_id,
                page_from=min(pages) if pages else None,
                page_to=max(pages) if pages else None,
                page_offsets=offsets,
                char_start=d.pieces[0].start,
                char_end=last.end,
                overlap_prefix_tokens=tokens.count(prefix) if prefix else 0,
                overlap_chars=lead,
            )
        )
        previous_body, previous_kind = body, d.kind
    return chunks
