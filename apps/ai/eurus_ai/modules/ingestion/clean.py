"""The text cleaner every parser runs (step 7 design, section 11.6).

Why each rule exists:
  - control characters (C0 except tab and line breaks, DEL, C1, U+FFFE, U+FFFF) are invisible, break keyword search, and
    a NUL can never be stored: PostgreSQL refuses it in text;
  - "<|" and "|>" are rewritten to "<" and ">", so document text cannot imitate a model's special tokens such as
    "<|endoftext|>" (the prompt itself is protected separately by the gateway's prompt tags);
  - Unicode NFC, so the same visible text always has the same bytes (and the same content hash);
  - ligatures (U+FB00-FB06) are expanded in PDF text only: PDF fonts emit them, and "ﬁle" would never match "file";
  - runs of spaces and tabs inside a line become one space; at most two line breaks in a row are kept.
"""

import re
import unicodedata

_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\ufffe\uffff]")
_SPECIAL_OPEN = re.compile(r"<\|")
_SPECIAL_CLOSE = re.compile(r"\|>")
_SPACES = re.compile(r"[ \t\u00a0\u2000-\u200a\u202f\u205f\u3000]+")
_MANY_BREAKS = re.compile(r"\n{3,}")
_LIGATURES = str.maketrans(
    {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl", "\ufb05": "st", "\ufb06": "st"}
)


def clean(text: str, *, pdf: bool = False, keep_spacing: bool = False) -> str:
    """Cleans one piece of text. `keep_spacing` leaves spaces alone (code blocks, where indentation means something)."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    text = _SPECIAL_OPEN.sub("<", text)
    text = _SPECIAL_CLOSE.sub(">", text)
    if pdf:
        text = text.translate(_LIGATURES).replace("\u00ad", "")  # soft hyphens are line-break hints, not text
    text = unicodedata.normalize("NFC", text)
    if not keep_spacing:
        text = "\n".join(_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    text = _MANY_BREAKS.sub("\n\n", text)
    return text.strip("\n") if keep_spacing else text.strip()
