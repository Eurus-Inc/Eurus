import io
from dataclasses import dataclass

TEXT_TYPES = ("text/plain", "text/markdown")


class ParseError(Exception):
    pass


@dataclass(frozen=True)
class Page:
    number: int | None  # None for formats without pages
    text: str


def parse(media_type: str, data: bytes) -> list[Page]:
    """Extracts text. Blocking and CPU-bound: call it through asyncio.to_thread."""
    if media_type in TEXT_TYPES:
        return [Page(None, data.decode("utf-8", errors="replace").replace("\x00", ""))]
    if media_type == "application/pdf":
        from pypdf import PdfReader  # imported here so text-only deployments do not load it

        try:
            reader = PdfReader(io.BytesIO(data))
            return [Page(i, (p.extract_text() or "").replace("\x00", "")) for i, p in enumerate(reader.pages, start=1)]
        except Exception as exc:
            raise ParseError(f"cannot read PDF: {exc}") from exc
    raise ParseError(f"unsupported media type {media_type}")
