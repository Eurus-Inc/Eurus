"""What runs INSIDE the parse child process: `python -I -m eurus_ai.modules.ingestion.child` (decision D-7f).

Protocol (isolate.py is the other side):
  stdin   one line of JSON (the header: document type, title, limits, chunk settings), then the file's raw bytes;
  stdout  ONE JSON document: {"ok": {...the chunks...}} or {"failure": "EUR-ING-10xx"};
  stderr  anything a library prints (the parent keeps at most 8 KB and logs only that something was printed).

Never pickle: a hostile file that took over this process must not be able to make the worker run code, and JSON is only
data. This process holds nothing worth stealing: its environment has no EURUS_* variable (no database address, no
key), and it never opens a connection. Before it parses, it limits its own memory (Linux) and CPU time, so a file that
explodes in the parser ends this process, not the worker.
"""

import json
import os
import resource
import sys

from .chunker import CHUNKER_VERSION, ChunkSettings, chunk_document, fts_config_for
from .errors import PermanentFailure


def _limit_resources(memory_mb: int, cpu_s: int) -> None:
    # RLIMIT_AS (address space) is the memory limit that works for C libraries such as PDFium. macOS does not apply it
    # reliably, so on a developer Mac only the time limits hold (the parent's wall clock always holds).
    if sys.platform.startswith("linux"):
        limit = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s + 5))


def run(header: dict, data: bytes) -> dict:
    """Parse and chunk one file. Returns the answer to print (also called directly by tests)."""
    from .parsers.markdown import parse_markdown
    from .parsers.pdf import parse_pdf
    from .parsers.text import parse_text

    limits = header["limits"]
    doc_type = header["docType"]
    try:
        if doc_type == "application/pdf":
            parsed = parse_pdf(data, max_pages=limits["maxPages"], max_chars=limits["maxTextChars"])
        elif doc_type == "text/markdown":
            parsed = parse_markdown(data, max_chars=limits["maxTextChars"])
        elif doc_type == "text/plain":
            parsed = parse_text(data, max_chars=limits["maxTextChars"])
        else:
            raise PermanentFailure("EUR-ING-1005")
        settings = ChunkSettings(**header["chunking"])
        chunks = chunk_document(parsed, header["title"], settings)
        if not chunks:
            raise PermanentFailure("EUR-ING-1007")
        if len(chunks) > limits["maxChunks"]:
            raise PermanentFailure("EUR-ING-1016")
    except PermanentFailure as failure:
        return {"failure": failure.failure.code}

    fts_config, language = fts_config_for(" ".join(c.content for c in chunks[:20]))
    return {
        "ok": {
            "parser": parsed.parser,
            "chunker": CHUNKER_VERSION,
            "pageCount": parsed.page_count,
            "pagesWithText": parsed.pages_with_text,
            "pagesNeedingOcr": parsed.pages_needing_ocr,
            "pagesUnreadable": parsed.pages_unreadable,
            "furnitureLines": parsed.furniture_lines,
            "warnings": parsed.warnings,
            "ftsConfig": fts_config,
            "language": language,
            "chunks": [
                {
                    "seq": c.seq,
                    "kind": c.kind,
                    "heading": c.heading,
                    "content": c.content,
                    "contentTokens": c.content_tokens,
                    "sectionPath": list(c.section_path),
                    "sectionId": c.section_id,
                    "pageFrom": c.page_from,
                    "pageTo": c.page_to,
                    "pageOffsets": c.page_offsets,
                    "charStart": c.char_start,
                    "charEnd": c.char_end,
                    "overlapPrefixTokens": c.overlap_prefix_tokens,
                    "overlapChars": c.overlap_chars,
                }
                for c in chunks
            ],
        }
    }


def main() -> None:
    # Keep a private copy of the real stdout for the answer, and send everything else that writes to stdout (a chatty
    # library) to stderr, so nothing can corrupt the JSON.
    answer_fd = os.dup(1)
    os.dup2(2, 1)
    stdin = sys.stdin.buffer
    header = json.loads(stdin.readline())
    _limit_resources(int(header["memoryMb"]), int(header["cpuSeconds"]))
    data = stdin.read()
    answer = json.dumps(run(header, data), ensure_ascii=False, separators=(",", ":")).encode()
    with os.fdopen(answer_fd, "wb") as out:
        out.write(answer)


if __name__ == "__main__":
    main()
