"""A tiny PDF writer for tests, so the repository holds no binary fixtures (step 7 design, test T9).

It writes just enough of the format for our parser's cases: pages of text lines in a standard font, a page that is only
an image (a "scan"), a font whose characters map to the private-use area (text with no usable meaning), bookmarks, and
an optional broken file. Encryption is added afterwards with pypdf (a test-only dependency).
"""

from dataclasses import dataclass, field


@dataclass
class Page:
    lines: list[str] = field(default_factory=list)
    # Draw a small grey image on the page (a scanned page has an image and no text).
    image: bool = False
    # Write the lines with a font whose text maps to private-use characters (U+E000...): a font with no Unicode map.
    private_use: bool = False


def _esc(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


TO_UNICODE_PUA = (
    b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap "
    b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def "
    b"/CMapName /Adobe-Identity-UCS def /CMapType 2 def "
    b"1 begincodespacerange <00> <FF> endcodespacerange "
    b"1 beginbfrange <20> <7E> <E000> endbfrange "
    b"endcmap CMapName currentdict /CMap defineresource pop end end"
)


def build_pdf(pages: list[Page], outline: list[tuple[str, int]] | None = None) -> bytes:
    """`outline`: (title, 0-based page index) bookmarks, in order."""
    objects: list[bytes] = []  # objects[i] is object number i + 1

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    def stream(data: bytes, extra: bytes = b"") -> bytes:
        return b"<< /Length %d %s>>\nstream\n" % (len(data), extra) + data + b"\nendstream"

    catalog = add(b"")  # filled in at the end
    pages_obj = add(b"")
    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    cmap = add(stream(TO_UNICODE_PUA))
    pua_font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /ToUnicode %d 0 R >>" % cmap)

    page_ids: list[int] = []
    for p in pages:
        ops = []
        if p.lines:
            name = b"/F2" if p.private_use else b"/F1"
            ops.append(b"BT " + name + b" 11 Tf 14 TL 72 760 Td")
            for line in p.lines:
                ops.append(b"(" + _esc(line).encode("latin-1") + b") Tj T*")
            ops.append(b"ET")
        if p.image:
            ops.append(b"q 200 0 0 200 72 300 cm BI /W 2 /H 2 /CS /G /BPC 8 ID \x00\xff\xff\x00 EI Q")
        content = add(stream(b"\n".join(ops)))
        page_ids.append(
            add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                b"/Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> >>" % (pages_obj, content, font, pua_font)
            )
        )

    outline_ref = b""
    if outline:
        root = add(b"")
        items = [add(b"") for _ in outline]
        for i, (title, page_index) in enumerate(outline):
            parts = [
                b"<< /Title (" + _esc(title).encode("latin-1") + b")",
                b"/Parent %d 0 R" % root,
                b"/Dest [%d 0 R /XYZ null null null]" % page_ids[page_index],
            ]
            if i > 0:
                parts.append(b"/Prev %d 0 R" % items[i - 1])
            if i < len(items) - 1:
                parts.append(b"/Next %d 0 R" % items[i + 1])
            objects[items[i] - 1] = b" ".join(parts) + b" >>"
        objects[root - 1] = b"<< /Type /Outlines /First %d 0 R /Last %d 0 R /Count %d >>" % (
            items[0],
            items[-1],
            len(items),
        )
        outline_ref = b" /Outlines %d 0 R /PageMode /UseOutlines" % root

    objects[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R%s >>" % (pages_obj, outline_ref)
    kids = b" ".join(b"%d 0 R" % i for i in page_ids)
    objects[pages_obj - 1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_ids))

    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for n, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, catalog, xref)
    return bytes(out)


def encrypt(pdf: bytes, *, user_password: str, owner_password: str) -> bytes:
    """The same PDF, encrypted. An empty user password means "opens without a password, with restrictions"."""
    import io

    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    writer.encrypt(user_password=user_password, owner_password=owner_password, algorithm="AES-128")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def text_page(n: int, words: int = 60) -> Page:
    """A page with enough real text to count as a text page (at least 50 characters)."""
    sentence = f"Page {n} explains how the policy works and what each employee must do next."
    lines = [sentence] * max(1, words // 12)
    return Page(lines=lines)
