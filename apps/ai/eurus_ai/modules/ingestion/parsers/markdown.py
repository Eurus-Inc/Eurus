"""Markdown (`text/markdown`; step 7 design, section 11.4; decision D-7h).

markdown-it-py reads the file as CommonMark (with GitHub tables), which is the only safe way to know what is a heading:
a regular expression cannot tell a "# comment" inside a code fence from a real heading (the archived code's gap N6).

Each top-level element becomes one block. Its text is taken from the ORIGINAL source lines (the parser's line map), so
emphasis, links and list markers stay as the author wrote them; models read Markdown well, and nothing is rebuilt.
  - Headings (ATX "##" and setext "===") build the section path. Only the parser removes a closing "#" run, so a heading
    "C#" stays "C#".
  - Fenced and indented code is one `code` block; "#" lines inside it are code, never headings.
  - A table is one `table` block; its first two source lines (the header and the delimiter row) are the header that is
    repeated when a large table is split.
  - Raw HTML blocks keep their text: <br> and <p> become line breaks, every other tag is removed. Inline code in
    ordinary paragraphs is never touched, so `List<String>` survives.
  - Front matter (a "---" block at the very top) is set aside and not indexed in step 7.
  - Images and links are kept as written. Nothing is ever fetched.
"""

import re

from markdown_it import MarkdownIt
from mdit_py_plugins.front_matter import front_matter_plugin

from ..clean import clean
from ..edm import Block, ParseResult, section_ids
from ..errors import PermanentFailure
from .text import decode_utf8

PARSER = "markdown/markdown-it-py@1"
_BREAK_TAGS = re.compile(r"<\s*(br|/?p)\b[^>]*>", re.IGNORECASE)
_ANY_TAG = re.compile(r"<[^>\n]+>")


def _md() -> MarkdownIt:
    return MarkdownIt("commonmark").enable("table").use(front_matter_plugin)


def parse_markdown(data: bytes, *, max_chars: int) -> ParseResult:
    source = decode_utf8(data).replace("\r\n", "\n").replace("\r", "\n")
    if len(source) > max_chars:
        raise PermanentFailure("EUR-ING-1014")
    lines = source.split("\n")
    tokens = _md().parse(source)

    def src(token) -> str:
        start, end = token.map
        return "\n".join(lines[start:end])

    stack: list[tuple[int, str]] = []  # (heading level, heading text) of the open sections
    blocks: list[Block] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        if t.level != 0 or t.map is None:
            i += 1
            continue
        kind = t.type
        if kind == "heading_open":
            level = int(t.tag[1])
            inline = tokens[i + 1] if i + 1 < len(tokens) else None
            title = clean(inline.content if inline is not None else "")
            stack = [(lv, txt) for lv, txt in stack if lv < level]
            if title:
                stack.append((level, title))
                blocks.append(Block(kind="heading", text=title, level=level, section_path=_path(stack)))
        elif kind in ("paragraph_open", "blockquote_open"):
            _add(blocks, "paragraph", clean(src(t)), stack)
        elif kind in ("bullet_list_open", "ordered_list_open"):
            # One block per top-level item; a nested list stays inside its item's source lines.
            close = kind.replace("_open", "_close")
            j = i + 1
            while j < len(tokens) and not (tokens[j].type == close and tokens[j].level == 0):
                if tokens[j].type == "list_item_open" and tokens[j].level == 1 and tokens[j].map is not None:
                    _add(
                        blocks, "list_item", clean(src(tokens[j]), keep_spacing=True), stack
                    )  # indentation shows nesting
                j += 1
            i = j
        elif kind in ("fence", "code_block"):
            _add(blocks, "code", clean(src(t), keep_spacing=True), stack)
        elif kind == "table_open":
            table = clean(src(t))
            _add(blocks, "table", table, stack, header_rows=min(2, table.count("\n") + 1))
        elif kind == "html_block":
            text = _ANY_TAG.sub("", _BREAK_TAGS.sub("\n", src(t)))
            _add(blocks, "html", clean(text), stack)
        # front_matter, hr and anything else: not indexed
        i += 1

    ids = section_ids([b.section_path for b in blocks])
    for b, sid in zip(blocks, ids, strict=True):
        b.section_id = sid
    return ParseResult(blocks=blocks, parser=PARSER)


def _path(stack: list[tuple[int, str]]) -> tuple[str, ...]:
    return tuple(text for _, text in stack)


def _add(blocks: list[Block], kind, text: str, stack, header_rows: int = 0) -> None:
    if text:
        blocks.append(Block(kind=kind, text=text, section_path=_path(stack), header_rows=header_rows))
