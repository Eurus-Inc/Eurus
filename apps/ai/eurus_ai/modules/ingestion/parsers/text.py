"""Plain text (`text/plain`; step 7 design, section 11.3; decision D-7i).

- Strict UTF-8 after removing a byte-order mark. The control plane already refuses files that are not UTF-8 or contain
  a NUL byte, so a decoding error here means the stored file changed: a permanent failure, never `errors="replace"`
  (which would silently put U+FFFD into the index).
- Paragraphs are split on blank lines. No heading guesses: the usual rule ("a short line in capitals is a heading")
  makes false headings out of lists and tables, and we have no evaluation yet to tune it.
- A .csv file arrives as text/plain and is indexed as text until structured data arrives (step 18).
"""

import re

from ..clean import clean
from ..edm import Block, ParseResult
from ..errors import PermanentFailure

PARSER = "text@1"
_BLANK_LINE = re.compile(r"\n[ \t]*\n")


def decode_utf8(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as err:
        raise PermanentFailure("EUR-ING-1006") from err


def parse_text(data: bytes, *, max_chars: int) -> ParseResult:
    text = decode_utf8(data)
    if len(text) > max_chars:
        raise PermanentFailure("EUR-ING-1014")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = []
    for part in _BLANK_LINE.split(text):
        cleaned = clean(part)
        if cleaned:
            blocks.append(Block(kind="paragraph", text=cleaned))
    return ParseResult(blocks=blocks, parser=PARSER)
