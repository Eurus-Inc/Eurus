"""Checking a stored file's real content before any parser sees it (decision D-7w; MBD §9.3 "the pipeline re-checks").

The control plane checks every upload (the first bytes of a PDF, valid UTF-8 for text). This second check sits in front
of our most exposed code, the parsers, and does not trust the declared type: it looks at the bytes themselves.
  - A file that starts like an archive (zip, gzip, 7z, rar, xz, zstd, lz4, tar, bzip2) or an executable (ELF, Mach-O,
    PE, WebAssembly, DEX), or a script (a first line "#!/path"), is refused whatever its declared type.
  - A declared PDF must start with "%PDF-". Declared text or Markdown must be UTF-8 with no NUL byte.
  - Then the malware scanner runs. No real scanner exists in the pilot: the slot is filled with `NoScanner`, which
    passes everything, and a real engine (ClamAV, Defender) is plugged in later without touching ingestion. A scanner
    that cannot finish ("error") refuses the file: the check fails closed.
A refusal is EUR-ING-1005 (the content is not a supported document type).
"""

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

_ARCHIVE_PREFIXES = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"PK\x07\x08",
    b"\x1f\x8b",
    b"\xfd7zXZ\x00",
    b"7z\xbc\xaf\x27\x1c",
    b"Rar!\x1a\x07\x00",
    b"Rar!\x1a\x07\x01\x00",
    b"\x04\x22\x4d\x18",
    b"\x28\xb5\x2f\xfd",
)
_EXECUTABLE_PREFIXES = (
    b"\x7fELF",
    b"\xca\xfe\xba\xbe",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\x00asm",
)
# These are also ordinary letters at the start of a text ("BZh...", "MZ..."), so they count only for non-text bytes.
_ARCHIVE_PREFIXES_IF_BINARY = (b"BZh",)
_EXECUTABLE_PREFIXES_IF_BINARY = (b"MZ", b"dex\n")
_TAR_MAGIC = b"ustar"
_TAR_OFFSET = 257
_BOM = b"\xef\xbb\xbf"
# A script's first line: "#!" and a program path. "#!important" in a Markdown file is not one.
_SHEBANG = re.compile(rb"#!\s*/")


class Refusal(StrEnum):
    ARCHIVE = "archive"
    EXECUTABLE = "executable"
    TYPE_MISMATCH = "type_mismatch"
    MALWARE = "malware"
    SCAN_ERROR = "scan_error"


class Verdict(StrEnum):
    CLEAN = "clean"
    INFECTED = "infected"
    ERROR = "error"


class MalwareScanner(Protocol):
    def scan(self, content: bytes) -> Verdict: ...


@dataclass(frozen=True, slots=True)
class NoScanner:
    """The empty slot: no scanning engine in the pilot. Recorded as a risk in the step 7 design (section 20)."""

    def scan(self, content: bytes) -> Verdict:
        return Verdict.CLEAN


def _is_utf8_text(content: bytes) -> bool:
    if b"\x00" in content:
        return False
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _starts(content: bytes, prefixes: tuple[bytes, ...]) -> bool:
    return any(content.startswith(p) for p in prefixes)


def refusal_for(content: bytes, doc_type: str, scanner: MalwareScanner | None = None) -> Refusal | None:
    """None when the bytes may go to the parser for `doc_type`; else why not."""
    is_text = _is_utf8_text(content)
    if _SHEBANG.match(content.removeprefix(_BOM).lstrip()):
        return Refusal.EXECUTABLE
    if not content.startswith(b"%PDF-"):
        tar = len(content) >= _TAR_OFFSET + len(_TAR_MAGIC) and content[_TAR_OFFSET : _TAR_OFFSET + 5] == _TAR_MAGIC
        if (
            _starts(content, _ARCHIVE_PREFIXES)
            or tar
            or (_starts(content, _ARCHIVE_PREFIXES_IF_BINARY) and not is_text)
        ):
            return Refusal.ARCHIVE
        if _starts(content, _EXECUTABLE_PREFIXES) or (_starts(content, _EXECUTABLE_PREFIXES_IF_BINARY) and not is_text):
            return Refusal.EXECUTABLE
    if doc_type == "application/pdf":
        if not content.startswith(b"%PDF-"):
            return Refusal.TYPE_MISMATCH
    elif doc_type in ("text/plain", "text/markdown"):
        if not is_text:
            return Refusal.TYPE_MISMATCH
    else:
        return Refusal.TYPE_MISMATCH
    verdict = (scanner or NoScanner()).scan(content)
    if verdict == Verdict.INFECTED:
        return Refusal.MALWARE
    if verdict != Verdict.CLEAN:
        return Refusal.SCAN_ERROR
    return None
