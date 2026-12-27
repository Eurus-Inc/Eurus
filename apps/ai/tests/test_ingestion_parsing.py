"""Ingestion's pure parts (step 7): the cleaner, the three parsers, the chunker and the content check.

No database here. The PDFs are written by tests/pdfs.py, so the repository holds no binary fixtures (design T9).
"""

import pytest

from eurus_ai.modules.ingestion import tokens
from eurus_ai.modules.ingestion.chunker import (
    ChunkSettings,
    chunk_document,
    contextual_heading,
    fts_config_for,
    sentence_spans,
)
from eurus_ai.modules.ingestion.clean import clean
from eurus_ai.modules.ingestion.content_check import Refusal, Verdict, refusal_for
from eurus_ai.modules.ingestion.edm import Block, ParseResult, section_ids
from eurus_ai.modules.ingestion.errors import PermanentFailure
from eurus_ai.modules.ingestion.parsers.markdown import parse_markdown
from eurus_ai.modules.ingestion.parsers.pdf import _join_pdfium_hyphens, parse_pdf, unreadable
from eurus_ai.modules.ingestion.parsers.text import parse_text

from .pdfs import Page, build_pdf, encrypt, text_page

BIG = 10_000_000


def code_of(fn, *args, **kwargs) -> str:
    with pytest.raises(PermanentFailure) as info:
        fn(*args, **kwargs)
    return info.value.failure.code


# ------------------------------------------------------------------------------------------------------ cleaner (T12)


def test_the_cleaner_removes_control_characters_and_special_token_lookalikes():
    text = clean("a\x00b\x07c\x7f\x85d\ufffee\uffff <|endoftext|> f")
    assert text == "abcde <endoftext> f"


def test_the_cleaner_normalises_and_keeps_paragraphs():
    assert clean("Cafe\u0301   is\t\topen\n\n\n\nNext") == "Café is open\n\nNext"


def test_ligatures_are_expanded_in_pdf_text_only():
    assert clean("\ufb01le", pdf=True) == "file"
    assert clean("\ufb01le") == "\ufb01le"
    assert clean("co\u00adoperate", pdf=True) == "cooperate"


def test_code_keeps_its_indentation():
    assert clean("def f():\n    return 1\n", keep_spacing=True) == "def f():\n    return 1"


# ------------------------------------------------------------------------------------------------------ text (D-7i)


def test_text_is_strict_utf8_and_a_bom_is_removed():
    r = parse_text(b"\xef\xbb\xbfFirst paragraph.\r\n\r\nSecond one.", max_chars=BIG)
    assert [b.text for b in r.blocks] == ["First paragraph.", "Second one."]
    assert code_of(parse_text, b"caf\xe9", max_chars=BIG) == "EUR-ING-1006"
    assert code_of(parse_text, b"x" * 50, max_chars=10) == "EUR-ING-1014"


def test_text_guesses_no_headings():
    r = parse_text(b"INTRODUCTION\n\nSome text.", max_chars=BIG)
    assert all(b.kind == "paragraph" and b.section_path == () for b in r.blocks)


# ------------------------------------------------------------------------------------------------------ markdown (T10)

MD = b"""---
title: secret front matter
---
# Guide

Intro with `List<String>` and *emphasis*.

## C#

```python
# not a heading
x = 1
```

| a | b |
|---|---|
| 1 | 2 |

- item one
- item two
  - nested

<div>Hello<br>World <b>bold</b></div>

Setext
------

Under setext.
"""


def test_markdown_structure_follows_commonmark():
    r = parse_markdown(MD, max_chars=BIG)
    kinds = [(b.kind, b.section_path) for b in r.blocks]
    assert ("heading", ("Guide", "C#")) in kinds, "C# keeps its #"
    code = next(b for b in r.blocks if b.kind == "code")
    assert "# not a heading" in code.text and code.section_path == ("Guide", "C#"), "# inside a fence is code"
    table = next(b for b in r.blocks if b.kind == "table")
    assert table.header_rows == 2 and table.text.startswith("| a | b |")
    assert any("`List<String>`" in b.text for b in r.blocks), "inline code is never stripped"
    assert not any("secret front matter" in b.text for b in r.blocks), "front matter is not indexed"
    html = next(b for b in r.blocks if b.kind == "html")
    assert html.text == "Hello\nWorld bold"
    nested = [b for b in r.blocks if b.kind == "list_item"]
    assert nested[1].text == "- item two\n  - nested", "a nested list keeps its indentation"
    assert r.blocks[-1].section_path == ("Guide", "Setext") and r.blocks[-1].section_id == "s1.2"


def test_markdown_with_a_bom_and_crlf():
    r = parse_markdown(b"\xef\xbb\xbf# Title\r\n\r\nBody text.\r\n", max_chars=BIG)
    assert [(b.kind, b.text) for b in r.blocks] == [("heading", "Title"), ("paragraph", "Body text.")]


def test_section_ids_are_positions_not_names():
    ids = section_ids([(), ("A",), ("A", "x"), ("A", "y"), ("B",), ("B", "x"), ("B", "x")])
    assert ids == [None, "s1", "s1.1", "s1.2", "s2", "s2.1", "s2.1"]


# ------------------------------------------------------------------------------------------------------ pdf (T9)


def test_a_pdf_with_text_outline_and_furniture():
    words = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot"]
    pages = [
        Page(lines=["ACME Handbook", f"This page is about {w} and the rules of annual leave for staff.", f"Page {i}"])
        for i, w in enumerate(words, start=1)
    ]
    r = parse_pdf(build_pdf(pages, outline=[("Intro", 0), ("Rules", 2)]), max_pages=100, max_chars=BIG)
    assert r.page_count == 6 and r.pages_with_text == 6
    assert [b.page for b in r.blocks] == [1, 2, 3, 4, 5, 6], "pages are 1-based"
    assert all("ACME Handbook" not in b.text and "Page " not in b.text for b in r.blocks), "header and footer removed"
    assert r.furniture_lines == 12 and "ING-PDF-FURNITURE-REMOVED" in r.warnings
    assert [b.section_path for b in r.blocks][:3] == [("Intro",), ("Intro",), ("Rules",)]


def test_pdf_passwords_damage_scans_and_limits():
    plain = build_pdf([text_page(1), text_page(2)])
    owner_only = encrypt(plain, user_password="", owner_password="owner")
    assert parse_pdf(owner_only, max_pages=10, max_chars=BIG).pages_with_text == 2, "an owner password still opens"
    locked = encrypt(plain, user_password="reader", owner_password="owner")
    assert code_of(parse_pdf, locked, max_pages=10, max_chars=BIG) == "EUR-ING-1010"
    assert code_of(parse_pdf, b"%PDF-1.7\nnot really a pdf", max_pages=10, max_chars=BIG) == "EUR-ING-1011"
    scan = build_pdf([Page(image=True), Page(image=True)])
    assert code_of(parse_pdf, scan, max_pages=10, max_chars=BIG) == "EUR-ING-1012"
    assert code_of(parse_pdf, plain, max_pages=1, max_chars=BIG) == "EUR-ING-1013"
    assert code_of(parse_pdf, plain, max_pages=10, max_chars=100) == "EUR-ING-1014"


def test_unreadable_pages_are_dropped_and_scanned_pages_reported():
    pdf = build_pdf(
        [
            text_page(1),
            Page(image=True),
            Page(lines=["This text uses a font whose characters map nowhere useful at all."], private_use=True),
        ]
    )
    r = parse_pdf(pdf, max_pages=10, max_chars=BIG)
    assert r.pages_needing_ocr == [2] and r.pages_unreadable == [3]
    assert {b.page for b in r.blocks} == {1}
    assert "ING-PDF-PAGES-NEED-OCR" in r.warnings and "ING-PDF-PAGE-UNREADABLE" in r.warnings
    only_garbage = build_pdf([Page(lines=["Garbage text from a font with no map, long enough."], private_use=True)])
    assert code_of(parse_pdf, only_garbage, max_pages=10, max_chars=BIG) == "EUR-ING-1015"


def test_the_garbage_glyph_rule():
    assert unreadable("\ue000\ue001\ue002 ab")
    assert unreadable("(cid:12)(cid:13)(cid:14) ab")
    assert not unreadable("A normal sentence with one odd \ue000 glyph in it.")


def test_line_end_hyphens():
    assert _join_pdfium_hyphens("work\ufffeflow Jean\ufffePierre 2020\ufffe2021") == "workflow Jean-Pierre 2020-2021"


# ------------------------------------------------------------------------------------------------------ chunker (T11)


def _doc(n_paragraphs: int, sentences: int = 5, section=("Rules",)) -> ParseResult:
    blocks = [Block("heading", section[-1], level=1, section_path=section)]
    for p in range(n_paragraphs):
        text = " ".join(
            f"Sentence {p}.{s} explains how annual leave works for new staff members." for s in range(sentences)
        )
        blocks.append(Block("paragraph", text, section_path=section, section_id="s1"))
    return ParseResult(blocks=blocks)


def _body(chunk) -> str:
    return chunk.content[chunk.overlap_chars :]


def test_chunks_stay_within_the_size_with_their_heading():
    s = ChunkSettings()
    chunks = chunk_document(_doc(40), "Leave policy", s)
    assert len(chunks) > 3
    for c in chunks:
        assert c.content_tokens <= s.size
        assert c.content.strip() and c.heading == "Leave policy > Rules"
        assert tokens.count(c.embedded_text()) == c.content_tokens


def test_every_character_is_in_exactly_one_chunk_in_order():
    doc = _doc(30)
    text = "\n\n".join(b.text for b in doc.blocks if b.kind != "heading")
    chunks = chunk_document(doc, "T", ChunkSettings())
    previous_end = 0
    for c in chunks:
        assert c.char_start >= previous_end, "in order, no overlap of bodies"
        body_words = _body(c).split()
        assert body_words == text[c.char_start : c.char_end].split(), "the body is that span of the document"
        previous_end = c.char_end
    covered = " ".join(text[c.char_start : c.char_end] for c in chunks).split()
    assert covered == text.split(), "nothing is lost"


def test_overlap_repeats_whole_sentences_within_a_section_only():
    chunks = chunk_document(_doc(30), "T", ChunkSettings())
    assert chunks[0].overlap_prefix_tokens == 0
    assert all(c.overlap_prefix_tokens > 0 for c in chunks[1:]), "every later chunk of the section starts with a copy"
    for prev, c in zip(chunks, chunks[1:], strict=False):
        prefix = c.content[: max(0, c.overlap_chars - 2)]
        assert c.overlap_prefix_tokens <= 64
        if prefix:
            assert _body(prev).endswith(prefix), "the copy is the end of the previous chunk"
            assert prefix.endswith("."), "whole sentences"
    two = ParseResult(
        blocks=[
            Block("paragraph", "First section text. " * 40, section_path=("A",), section_id="s1"),
            Block("paragraph", "Second section text. " * 40, section_path=("B",), section_id="s2"),
        ]
    )
    chunks = chunk_document(two, "T", ChunkSettings())
    first_b = next(c for c in chunks if c.section_path == ("B",))
    assert first_b.overlap_prefix_tokens == 0, "no overlap across sections"


def test_small_tails_merge_and_tables_stay_whole_or_repeat_their_header():
    table = "| a | b |\n|---|---|\n" + "\n".join(f"| row {i} | value {i} |" for i in range(5))
    doc = ParseResult(
        blocks=[
            Block("paragraph", "A short intro.", section_path=("S",), section_id="s1"),
            Block("paragraph", "Another short line.", section_path=("S",), section_id="s1"),
            Block("table", table, section_path=("S",), section_id="s1", header_rows=2),
        ]
    )
    chunks = chunk_document(doc, "T", ChunkSettings())
    assert [c.kind for c in chunks] == ["text", "table"]
    assert chunks[0].content == "A short intro.\n\nAnother short line.", "small pieces are packed together"
    big = "| a | b |\n|---|---|\n" + "\n".join(f"| row {i} | value number {i} here |" for i in range(600))
    doc = ParseResult(blocks=[Block("table", big, section_path=("S",), section_id="s1", header_rows=2)])
    s = ChunkSettings()
    parts = chunk_document(doc, "T", s)
    assert len(parts) > 2 and all(p.kind == "table" for p in parts)
    assert all(p.content.startswith("| a | b |\n|---|---|\n") for p in parts), "the header is repeated"
    assert all(p.content_tokens <= s.table_max for p in parts), "the header counts in the budget"
    rows = [ln for p in parts for ln in p.content.split("\n")[2:]]
    assert rows == big.split("\n")[2:], "every row once, in order"


def test_a_table_with_a_huge_header_does_not_repeat_it():
    header = "| " + " | ".join(f"column number {i} with a long name" for i in range(80)) + " |\n|" + "---|" * 80
    rows = "\n".join(f"| row {i} |" for i in range(200))
    doc = ParseResult(
        blocks=[Block("table", header + "\n" + rows, section_path=("S",), section_id="s1", header_rows=2)]
    )
    s = ChunkSettings()
    parts = chunk_document(doc, "T", s)
    assert 1 < len(parts) < 20, "a few parts, not one per character"
    assert all(p.content_tokens <= s.table_max for p in parts)
    assert sum(p.content.count("| row ") for p in parts) == 200
    table = header + "\n" + rows
    assert sum(len(p.content) for p in parts) < 1.2 * len(table), "the header is not copied into every part"


def test_page_offsets_cover_every_page_of_the_range():
    blocks = [
        Block("paragraph", "Text on page four.", page=4, section_path=("S",), section_id="s1"),
        Block("paragraph", "Text on page six.", page=6, section_path=("S",), section_id="s1"),
    ]
    [c] = chunk_document(ParseResult(blocks=blocks), "T", ChunkSettings())
    assert (c.page_from, c.page_to) == (4, 6) and len(c.page_offsets) == 3
    assert c.content[c.page_offsets[0] :].startswith("Text on page four")
    assert c.page_offsets[1] == c.page_offsets[2], "the missing page 5 starts where page 6 does"
    assert c.content[c.page_offsets[2] :].startswith("Text on page six")


def test_text_without_spaces_is_cut_at_the_hard_cap():
    doc = ParseResult(blocks=[Block("paragraph", "x" * 20_000)])
    chunks = chunk_document(doc, "", ChunkSettings())
    assert len(chunks) >= 5 and all(len(c.content) <= 4000 for c in chunks)
    assert "".join(c.content[c.overlap_chars :] for c in chunks) == "x" * 20_000


def test_chunks_may_span_pages_and_record_where_each_page_starts():
    blocks = [
        Block("paragraph", f"Page {p} says something short about leave.", page=p, section_path=("S",), section_id="s1")
        for p in (1, 2, 3)
    ]
    [c] = chunk_document(ParseResult(blocks=blocks), "T", ChunkSettings())
    assert (c.page_from, c.page_to) == (1, 3)
    assert [c.content[o : o + 6] for o in c.page_offsets] == ["Page 1", "Page 2", "Page 3"]


def test_chunking_is_deterministic():
    a = chunk_document(_doc(25), "T", ChunkSettings())
    b = chunk_document(_doc(25), "T", ChunkSettings())
    assert [(c.content, c.char_start, c.overlap_chars) for c in a] == [
        (c.content, c.char_start, c.overlap_chars) for c in b
    ]


def test_the_heading_takes_at_most_a_quarter():
    long_path = tuple(f"Section with a rather long heading number {i}" for i in range(20))
    h = contextual_heading("Title", long_path, 128)
    assert tokens.count(h) <= 128 and h.startswith("Title > ") and h.endswith("number 19"), "the nearest ones stay"


def test_sentences_respect_abbreviations():
    spans = sentence_spans("See e.g. The rule. Dr. Who agrees! Next one? 2 more。最后")
    parts = ["See e.g. The rule.", "Dr. Who agrees!", "Next one?", "2 more。", "最后"]
    text = "See e.g. The rule. Dr. Who agrees! Next one? 2 more。最后"
    assert [text[a:b] for a, b in spans] == parts


def test_the_keyword_configuration_is_english_only_for_english_text():
    assert (
        fts_config_for("This is the policy for all of the staff and it is in force from the first of May. " * 3)[0]
        == "english"
    )
    assert (
        fts_config_for("Dies ist die Richtlinie für alle Mitarbeiter und sie gilt ab dem ersten Mai. " * 3)[0]
        == "simple"
    )
    assert fts_config_for("too short")[0] == "simple"


# ------------------------------------------------------------------------------------------------------ content (D-7w)


@pytest.mark.parametrize(
    "data,doc_type,expected",
    [
        (b"%PDF-1.7 ...", "application/pdf", None),
        (b"Plain text", "text/plain", None),
        (b"# Title", "text/markdown", None),
        (b"MZ is also a word", "text/plain", None),
        (b"PK\x03\x04zipdata", "application/pdf", Refusal.ARCHIVE),
        (b"\x7fELF\x02\x01", "text/plain", Refusal.EXECUTABLE),
        (b"#!/bin/sh\nrm -rf /", "text/plain", Refusal.EXECUTABLE),
        (b"#! /usr/bin/env python", "text/markdown", Refusal.EXECUTABLE),
        (b"#!important heading\n\ntext", "text/markdown", None),
        (b"\x1f\x8b\x08\x00", "text/markdown", Refusal.ARCHIVE),
        (b"plain text", "application/pdf", Refusal.TYPE_MISMATCH),
        (b"bad \xff bytes", "text/plain", Refusal.TYPE_MISMATCH),
        (b"nul \x00 byte", "text/markdown", Refusal.TYPE_MISMATCH),
        (b"anything", "image/png", Refusal.TYPE_MISMATCH),
    ],
)
def test_the_content_check(data, doc_type, expected):
    assert refusal_for(data, doc_type) == expected


def test_the_scanner_slot_fails_closed():
    class Broken:
        def scan(self, content: bytes) -> Verdict:
            return Verdict.ERROR

    class Finds:
        def scan(self, content: bytes) -> Verdict:
            return Verdict.INFECTED

    assert refusal_for(b"text", "text/plain", Broken()) == Refusal.SCAN_ERROR
    assert refusal_for(b"text", "text/plain", Finds()) == Refusal.MALWARE
