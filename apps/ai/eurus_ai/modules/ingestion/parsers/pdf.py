"""PDF (`application/pdf`; step 7 design, section 11.5; decision D-7g). The text layer only, with PDFium.

In order:
  1. Open with the empty password. A file with only an "owner" password (printing or copying restricted) opens; a file
     that needs a password to be read fails as EUR-ING-1010; a file PDFium cannot open at all is EUR-ING-1011.
  2. Too many pages: EUR-ING-1013, before any page is read.
  3. Triage each page: TEXT (at least 50 non-space characters, the MBD's rule), BLANK (nothing), or NEEDS OCR (images
     but almost no text). A document with no text page is a scan: EUR-ING-1012 (OCR is not available yet).
  4. A page whose text is mostly private-use characters, U+FFFD or "(cid:N)" runs came from fonts without a character
     map: its text means nothing, so it is dropped and logged. If every text page is dropped: EUR-ING-1015.
  5. Page furniture: a first-two or last-two line that repeats (digits ignored) on at least half the pages, and on at
     least 3, is a running header or footer and is removed.
  6. Hyphenation at line ends ("work-\\nflow") is joined only when a letter comes before the hyphen and the next line
     starts with a lower-case letter, so "Jean-\\nPierre" and "2020-\\n2021" stay as they are.
  7. Sections come from the bookmarks (outline): each page gets the path of the last bookmark that starts on or before
     it. Without bookmarks the path is empty. Headings guessed from font sizes wait for evaluation.

Every native handle (page, text page, document) is closed in a `finally`: PDFium keeps memory until then. If the child's
memory has grown by more than 256 MiB since the document was opened (fonts piling up, page after page), the document is
re-opened before the next page.
"""

import math
import re
import resource
import sys
import unicodedata
from collections import Counter

from ..clean import clean
from ..edm import Block, ParseResult, section_ids
from ..errors import PermanentFailure

MIN_TEXT_CHARS = 50  # MBD §9.5.2: fewer non-space characters than this on a page means "no text layer here"
UNREADABLE_SHARE = 0.30  # a page whose visible characters are more than 30 % garbage is dropped
REOPEN_GROWTH_BYTES = 256 * 1024 * 1024
FURNITURE_MAX_CHARS = 80  # running headers and footers are short; a long repeated line is more likely real text
_CID = re.compile(r"\(cid:\d+\)")
_DIGITS = re.compile(r"\d+")
_HYPHEN_BREAK = re.compile(r"([^\W\d_])-\n([a-z])")
# PDFium itself reports a hyphen at the end of a line as U+FFFE and drops the line break ("work\ufffeflow").
_PDFIUM_HYPHEN = re.compile("([^\\W\\d_])?\ufffe(.)?", re.DOTALL)


def _join_pdfium_hyphens(text: str) -> str:
    """The same rule as for "-\\n": join only a letter and a lower-case letter; otherwise keep a real hyphen."""

    def one(m: re.Match) -> str:
        before, after = m.group(1) or "", m.group(2) or ""
        if before and after.islower():
            return before + after
        return before + "-" + after

    return _PDFIUM_HYPHEN.sub(one, text)


_BLANK_LINE = re.compile(r"\n[ \t]*\n")


def _parser_name() -> str:
    import pypdfium2

    version = pypdfium2.version.PYPDFIUM_INFO
    return f"pdf/pypdfium2-{version.major}.{version.minor}@1"


def _rss_bytes() -> int:
    """Resident memory of this process now. Linux: /proc/self/statm. Elsewhere only the peak is known (a developer
    Mac), which is good enough there because the baseline is taken again after every re-open."""
    try:
        with open("/proc/self/statm", encoding="ascii") as f:
            return int(f.read().split()[1]) * resource.getpagesize()
    except OSError:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024


def unreadable(text: str) -> bool:
    """True when more than 30 % of the page's visible characters carry no meaning."""
    cid_chars = sum(len(m) for m in _CID.findall(text))
    visible = 0
    bad = 0
    for ch in _CID.sub("", text):
        if ch.isspace():
            continue
        visible += 1
        if ch == "\ufffd" or unicodedata.category(ch) == "Co":
            bad += 1
    visible += cid_chars
    bad += cid_chars
    return visible > 0 and bad > visible * UNREADABLE_SHARE


def _visible(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _read_pages(
    data: bytes, max_pages: int, max_chars: int
) -> tuple[list[str], list[bool], list[tuple[int, str, int]]]:
    """Text of every page, whether each page has images, and the outline as (level, title, 0-based page)."""
    import pypdfium2 as pdfium
    import pypdfium2.raw as raw

    def open_doc():
        try:
            return pdfium.PdfDocument(data, password="")
        except pdfium.PdfiumError as err:
            if getattr(err, "err_code", None) == raw.FPDF_ERR_PASSWORD:
                raise PermanentFailure("EUR-ING-1010") from err
            raise PermanentFailure("EUR-ING-1011") from err

    pdf = open_doc()
    try:
        count = len(pdf)
        if count > max_pages:
            raise PermanentFailure("EUR-ING-1013")
        outline: list[tuple[int, str, int]] = []
        try:
            for item in pdf.get_toc():
                dest = item.get_dest()
                index = dest.get_index() if dest is not None else None
                title = clean(item.get_title() or "")
                if index is not None and title and 0 <= index < count:
                    outline.append((item.level, title, index))
        except Exception:  # noqa: BLE001 - a broken outline is no reason to lose the text
            outline = []
        texts: list[str] = []
        images: list[bool] = []
        total = 0
        rss_at_open = _rss_bytes()
        for index in range(count):
            if _rss_bytes() - rss_at_open > REOPEN_GROWTH_BYTES:
                pdf.close()
                pdf = open_doc()
                # A new baseline: if memory did not come back, re-opening again would only parse the whole file once
                # per page from here on; the child's memory limit is the backstop for a file that keeps growing.
                rss_at_open = _rss_bytes()
            page = pdf[index]
            try:
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_range() if textpage.count_chars() > 0 else ""
                finally:
                    textpage.close()
                has_image = False
                if _visible(text) < MIN_TEXT_CHARS:
                    has_image = any(True for _ in page.get_objects(filter=(raw.FPDF_PAGEOBJ_IMAGE,), max_depth=3))
            finally:
                page.close()
            total += len(text)
            if total > max_chars:
                raise PermanentFailure("EUR-ING-1014")
            texts.append(text)
            images.append(has_image)
        return texts, images, outline
    finally:
        pdf.close()


def _furniture(pages: list[list[str]]) -> set[str]:
    """Header and footer lines: among the first two and last two lines of each page, the ones that repeat."""
    seen: Counter[str] = Counter()
    for lines in pages:
        candidates = {
            _DIGITS.sub("#", ln.strip().lower())
            for ln in lines[:2] + lines[-2:]
            if ln.strip() and len(ln.strip()) <= FURNITURE_MAX_CHARS
        }
        seen.update(candidates)
    threshold = max(3, math.ceil(len(pages) / 2))
    return {key for key, n in seen.items() if n >= threshold}


def parse_pdf(data: bytes, *, max_pages: int, max_chars: int) -> ParseResult:
    texts, images, outline = _read_pages(data, max_pages, max_chars)
    result = ParseResult(blocks=[], page_count=len(texts), parser=_parser_name())

    kept: dict[int, list[str]] = {}  # 1-based page -> its lines
    for n, (raw_text, has_image) in enumerate(zip(texts, images, strict=True), start=1):
        text = _join_pdfium_hyphens(raw_text.replace("\r\n", "\n").replace("\r", "\n"))
        if _visible(text) >= MIN_TEXT_CHARS:
            if unreadable(text):
                result.pages_unreadable.append(n)
                continue
            kept[n] = text.split("\n")
        elif has_image:
            result.pages_needing_ocr.append(n)
        elif _visible(text) > 0:
            kept[n] = text.split("\n")  # a short page of real text (a title page): keep it

    if not any(_visible("\n".join(lines)) >= MIN_TEXT_CHARS for lines in kept.values()):
        if result.pages_unreadable:
            raise PermanentFailure("EUR-ING-1015")
        raise PermanentFailure("EUR-ING-1012")
    result.pages_with_text = len(kept)

    furniture = _furniture(list(kept.values())) if len(kept) >= 3 else set()
    # The outline, as the section path of every page.
    paths: dict[int, tuple[str, ...]] = {}
    stack: list[tuple[int, str]] = []
    marks = sorted(outline, key=lambda m: m[2])
    m = 0
    for n in range(1, len(texts) + 1):
        while m < len(marks) and marks[m][2] <= n - 1:
            level, title, _ = marks[m]
            stack = [(lv, t) for lv, t in stack if lv < level]
            stack.append((level, title))
            m += 1
        paths[n] = tuple(t for _, t in stack)

    for n, lines in kept.items():
        if furniture:
            edge = set(range(min(2, len(lines)))) | set(range(max(0, len(lines) - 2), len(lines)))
            before = len(lines)
            lines = [
                ln
                for i, ln in enumerate(lines)
                if not (i in edge and _DIGITS.sub("#", ln.strip().lower()) in furniture)
            ]
            result.furniture_lines += before - len(lines)
        page_text = _HYPHEN_BREAK.sub(r"\1\2", "\n".join(lines))
        for part in _BLANK_LINE.split(page_text):
            cleaned = clean(part, pdf=True)
            if cleaned:
                result.blocks.append(Block(kind="paragraph", text=cleaned, page=n, section_path=paths[n]))

    ids = section_ids([b.section_path for b in result.blocks])
    for b, sid in zip(result.blocks, ids, strict=True):
        b.section_id = sid
    if result.pages_needing_ocr:
        result.warnings.append("ING-PDF-PAGES-NEED-OCR")
    if result.pages_unreadable:
        result.warnings.append("ING-PDF-PAGE-UNREADABLE")
    if result.furniture_lines:
        result.warnings.append("ING-PDF-FURNITURE-REMOVED")
    return result
