"""One uploaded document, from event to searchable chunks (step 7 design, sections 7.2, 9 and 13; decision D-7b).

It runs on the outbox's LEASE path, because it waits on a parser and a model for seconds or minutes:

  compute (no transaction open; the lease is renewed every 20 s)
    1. begin run      short transaction: is this attempt still wanted? which index version does it write?
    2. space          the dataset's embedding space (locked on its first document) and that space's vector index
    3. fetch          the file, with the tenant key, size and content checks
    4. parse + chunk  in a killable child process, with time and memory limits
    5. embed + write  per batch of 64: reuse vectors made before for the same text, embed the rest, write the batch
                      under the run's index version (invisible to readers), behind the fence
  apply (the outbox's short transaction, only while we still hold the lease)
    6. switch         check that every chunk and vector is there, make the version the one readers see, delete the
                      others, publish `indexed`; or write `failed` and publish it

Failures (errors.py): a permanent one becomes a `failed` answer at once. A transient one raises, so the outbox retries
with back-off; on the LAST delivery attempt it becomes a `failed` answer with the transient code instead. A parse that
times out or crashes counts as transient the first time and permanent the second time, for the same attempt.
"""

import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import psycopg

from eurus_ai.chassis.db import Conn
from eurus_ai.chassis.ids import is_uuid
from eurus_ai.chassis.outbox import MAX_ATTEMPTS, Lease, OutboxEvent, PermanentError
from eurus_ai.chassis.tenant import TenantContext

from . import isolate, runtime, spaces, state
from .chunker import CHUNKER_VERSION
from .embed import embed_texts
from .errors import CODES, Failure, PermanentFailure, TransientError
from .fetch import fetch
from .state import Indexed, Run, Stop, Upload

log = logging.getLogger("eurus_ai.ingestion")

SUPPORTED_TYPES = ("application/pdf", "text/plain", "text/markdown")


@dataclass(frozen=True, slots=True)
class Noop:
    """Nothing to write (deleted, superseded, already done, or fenced while running)."""

    reason: str


@dataclass(frozen=True, slots=True)
class Answer:
    up: Upload
    run: Run
    failure: Failure | None = None
    indexed: Indexed | None = None
    # The fifth and last delivery: a problem found in apply must answer `failed` too, never park the event.
    final: bool = False


def parse_upload(event: OutboxEvent) -> Upload:
    """The uploaded event's fields. A malformed event can never succeed, so it is parked (PermanentError)."""
    d = event.data
    attempt = d.get("attempt")
    fields = (d.get("datasetId"), d.get("documentId"), d.get("docType"), d.get("title"), d.get("objectKey"))
    if (
        not is_uuid(d.get("datasetId"))
        or not is_uuid(d.get("documentId"))
        or not isinstance(attempt, int)
        or isinstance(attempt, bool)
        or attempt < 1
        or not all(isinstance(f, str) for f in fields[2:])
    ):
        raise PermanentError("the uploaded event is missing or has invalid fields")
    return Upload(
        dataset_id=d["datasetId"],
        document_id=d["documentId"],
        attempt=attempt,
        doc_type=d["docType"],
        title=d["title"][:500],
        object_key=d["objectKey"],
    )


# ------------------------------------------------------------------------------------------------------ compute


async def compute(event: OutboxEvent, ctx: TenantContext, lease: Lease) -> Noop | Answer:
    rt = runtime.current()
    db = rt.chassis.db
    up = parse_upload(event)
    final = lease.claim.attempts >= MAX_ATTEMPTS
    async with db.tenant_tx(ctx) as tx:
        begun = await state.begin_run(tx, up, lease.claim.worker)
    if isinstance(begun, Stop):
        return Noop(begun.reason)
    try:
        indexed = await _index(rt, ctx, up, begun, lease)
    except PermanentFailure as failure:
        return Answer(up, begun, failure=failure.failure)
    except TransientError as err:
        if final:
            return Answer(up, begun, failure=Failure.of(err.code))
        raise
    except Exception:
        # Anything else (the database, a bug, a child that cannot even start): retried; on the last attempt it still
        # answers, so the document never waits for the control plane's 30-minute stuck sweep.
        if final:
            log.exception("indexing of document %s failed on its last attempt", up.document_id)
            return Answer(up, begun, failure=Failure.of("EUR-ING-1019"))
        raise
    if indexed is None:
        return Noop("fenced")
    return Answer(up, begun, indexed=indexed, final=final)


async def _stage(ctx: TenantContext, job_id: str, stage: str, progress: int) -> None:
    async with runtime.current().chassis.db.tenant_tx(ctx) as tx:
        await state.set_stage(tx, job_id, stage, progress)


async def _index(rt: runtime.Runtime, ctx: TenantContext, up: Upload, run: Run, lease: Lease) -> Indexed | None:
    db = rt.chassis.db
    s = rt.settings
    timings: dict[str, int] = {}
    t = time.monotonic()

    def lap(name: str) -> None:
        nonlocal t
        now = time.monotonic()
        timings[name] = round((now - t) * 1000)
        t = now

    if up.doc_type not in SUPPORTED_TYPES:
        raise PermanentFailure("EUR-ING-1005")

    # 2. The dataset's embedding space.
    async with db.tenant_tx(ctx) as tx:
        space, created = await spaces.dataset_space(tx, up.dataset_id)
    if created or space.status == "building":
        await spaces.ensure_space_index_quietly(db, ctx, space)

    # 3. Fetch.
    data, sha = await fetch(rt.chassis.objects, ctx, up, max_bytes=s.max_file_bytes, scanner=rt.scanner)
    lap("fetchMs")
    await _stage(ctx, run.job_id, "parsing", 10)

    # 4. Parse and chunk, in the child.
    header = {
        "docType": up.doc_type,
        "title": up.title,
        "limits": {"maxPages": s.max_pages, "maxTextChars": s.max_text_chars, "maxChunks": s.max_chunks},
        # Platform settings in step 7; per dataset when the control plane has dataset settings (MBD §9.11).
        "chunking": {
            "size": s.chunking.size,
            "overlap": s.chunking.overlap,
            "min_tokens": s.chunking.min_tokens,
            "table_max": s.chunking.table_max,
        },
        "memoryMb": s.parse_memory_mb,
        "cpuSeconds": int(s.parse_timeout_for(len(data))) + 10,
    }
    async with rt.slots():
        try:
            answer = await isolate.run_child(
                header, data, timeout_s=s.parse_timeout_for(len(data)), command=rt.child_command
            )
            parsed = _checked_answer(answer)
        except (isolate.ChildTimeout, isolate.ChildCrashed) as err:
            code = "EUR-ING-1008" if isinstance(err, isolate.ChildTimeout) else "EUR-ING-1009"
            async with db.tenant_tx(ctx) as tx:
                crashes = await state.count_parse_crash(tx, run.job_id)
            if crashes >= 2:
                raise PermanentFailure(code) from err
            raise TransientError(code, str(err)) from err
    if isinstance(parsed, Failure):
        raise PermanentFailure(parsed.code)
    lap("parseMs")
    chunks = parsed["chunks"]
    await _stage(ctx, run.job_id, "embedding", 30)

    # 5. Embed and write, one batch at a time.
    reused = 0
    retries = 0
    tokens_total = 0
    size = s.embed_batch_size
    for first in range(0, len(chunks), size):
        if lease.is_lost:
            return None
        batch = chunks[first : first + size]
        rows = [_row(up, run, parsed, c) for c in batch]
        tokens_total += sum(c["contentTokens"] for c in batch)
        async with db.tenant_tx(ctx) as tx:
            known = await state.reusable_vectors(tx, space.embedding_space_id, [r["content_hash"] for r in rows])
        missing = [i for i, r in enumerate(rows) if r["content_hash"] not in known]
        made: dict[int, str] = {}
        if missing:
            vectors, n = await embed_texts(
                ctx,
                space,
                [rows[i]["embed_text"] for i in missing],
                job_id=run.job_id,
                dataset_id=up.dataset_id,
                retry_delays_s=s.embed_retry_delays_s,
                max_retry_after_s=s.embed_max_retry_after_s,
            )
            retries += n
            made = dict(zip(missing, vectors, strict=True))
        reused += len(rows) - len(missing)
        vectors_in_order = [made[i] if i in made else known[r["content_hash"]] for i, r in enumerate(rows)]
        progress = 30 + int(60 * min(len(chunks), first + size) / len(chunks))
        if not await _write(ctx, up, run, space.embedding_space_id, rows, vectors_in_order, progress):
            return None  # fenced: deleted, or a newer attempt took over
    # Every row is there before we ask apply to switch (a lost batch is retried here, where the last attempt can still
    # answer, rather than found inside apply).
    async with db.tenant_tx(ctx) as tx:
        found = await state.count_version(tx, up.document_id, run.index_version, space.embedding_space_id, len(chunks))
    if found != (len(chunks), len(chunks)):
        raise TransientError("EUR-ING-1019", f"rows missing before the switch: {found} of {len(chunks)}")
    lap("embedAndWriteMs")

    warnings = list(parsed["warnings"])
    if retries:
        warnings.append("ING-EMBED-RETRIED")
    settings_hash = hashlib.sha256(json.dumps(s.chunking.as_dict(), sort_keys=True).encode()).hexdigest()[:16]
    return Indexed(
        run=run,
        space_id=space.embedding_space_id,
        chunk_count=len(chunks),
        token_count=tokens_total,
        page_count=parsed["pageCount"],
        partial=bool(parsed["pagesNeedingOcr"] or parsed["pagesUnreadable"]),
        warnings=warnings,
        input_sha256=sha,
        parser=parsed["parser"],
        chunker=CHUNKER_VERSION,
        settings_hash=settings_hash,
        details={
            "name": "index",
            "timings": timings,
            "chunks": len(chunks),
            "reusedVectors": reused,
            "embedRetries": retries,
            "furnitureLines": parsed["furnitureLines"],
            "warningDetails": {
                "ING-PDF-PAGES-NEED-OCR": {"pages": parsed["pagesNeedingOcr"][:200]},
                "ING-PDF-PAGE-UNREADABLE": {"pages": parsed["pagesUnreadable"][:200]},
                "ING-PDF-FURNITURE-REMOVED": {"lines": parsed["furnitureLines"]},
                "ING-EMBED-RETRIED": {"retries": retries},
            },
        },
    )


async def _write(ctx: TenantContext, up: Upload, run: Run, space_id: str, rows, vectors, progress: int) -> bool:
    """One batch write; a database error is tried once more, then the run raises (transient)."""
    db = runtime.current().chassis.db
    for attempt in (1, 2):
        try:
            async with db.tenant_tx(ctx) as tx:
                return await state.write_batch(tx, up, run, space_id, rows, vectors, progress)
        except psycopg.Error as err:
            if attempt == 2:
                raise TransientError("EUR-ING-1019", f"a batch could not be written: {type(err).__name__}") from err
    return False  # not reached


def _row(up: Upload, run: Run, parsed: dict, c: dict) -> dict[str, Any]:
    heading, content = c["heading"], c["content"]
    embed_text = f"{heading}\n\n{content}" if heading else content
    return {
        "chunk_id": state.chunk_id(up.document_id, run.index_version, c["seq"]),
        "dataset_id": up.dataset_id,
        "document_id": up.document_id,
        "index_version": run.index_version,
        "seq": c["seq"],
        "kind": c["kind"],
        "heading": heading,
        "content": content,
        "content_tokens": c["contentTokens"],
        "section_path": c["sectionPath"],
        "section_id": c["sectionId"],
        "page_from": c["pageFrom"],
        "page_to": c["pageTo"],
        "page_offsets": c["pageOffsets"],
        "char_start": c["charStart"],
        "char_end": c["charEnd"],
        "overlap_prefix_tokens": c["overlapPrefixTokens"],
        "language": parsed["language"],
        "fts_config": parsed["ftsConfig"],
        "content_hash": hashlib.sha256(embed_text.encode()).hexdigest(),
        "metadata": json.dumps({"overlapChars": c["overlapChars"]}),
        "embed_text": embed_text,
    }


# ------------------------------------------------------------------------------------------------- the child's answer

_CHUNK_FIELDS: dict[str, tuple[type, ...]] = {
    "seq": (int,),
    "kind": (str,),
    "heading": (str,),
    "content": (str,),
    "contentTokens": (int,),
    "sectionPath": (list,),
    "sectionId": (str, type(None)),
    "pageFrom": (int, type(None)),
    "pageTo": (int, type(None)),
    "pageOffsets": (list, type(None)),
    "charStart": (int,),
    "charEnd": (int,),
    "overlapPrefixTokens": (int,),
    "overlapChars": (int,),
}


def _checked_answer(answer: dict) -> dict | Failure:
    """The child's JSON, checked field by field before anything is written. A bad answer counts as a crash."""
    if "failure" in answer:
        code = answer["failure"]
        if not isinstance(code, str) or code not in CODES or CODES[code][0] not in ("parse", "chunk"):
            raise isolate.ChildCrashed("the parse child answered an unknown failure")
        return Failure.of(code)
    ok = answer["ok"]
    try:
        if ok["ftsConfig"] not in ("english", "simple") or not isinstance(ok["parser"], str):
            raise ValueError("header")
        for key in ("pagesNeedingOcr", "pagesUnreadable", "warnings"):
            if not isinstance(ok[key], list):
                raise ValueError(key)
        chunks = ok["chunks"]
        if not isinstance(chunks, list) or not chunks:
            raise ValueError("chunks")
        for i, c in enumerate(chunks):
            for name, types in _CHUNK_FIELDS.items():
                if not isinstance(c[name], types) or isinstance(c[name], bool):
                    raise ValueError(name)
            if c["seq"] != i or c["kind"] not in ("text", "table", "code") or not c["content"].strip():
                raise ValueError("chunk")
            if not all(isinstance(p, str) for p in c["sectionPath"]):
                raise ValueError("sectionPath")
    except (KeyError, TypeError, ValueError) as err:
        raise isolate.ChildCrashed(f"the parse child's answer is invalid ({err})") from err
    return ok


# ------------------------------------------------------------------------------------------------------ apply


async def apply(event: OutboxEvent, ctx: TenantContext, result: Noop | Answer, conn: Conn) -> None:
    """The outbox's short transaction (we still hold the lease): write the answer and publish it, or nothing."""
    if isinstance(result, Noop):
        return
    if result.failure is not None:
        await state.fail(conn, ctx, result.up, result.run, result.failure)
    elif result.indexed is not None:
        try:
            async with conn.transaction():  # a savepoint: a failed switch leaves nothing behind
                await state.switch(conn, ctx, result.up, result.indexed)
        except state.CountMismatch:
            if not result.final:
                raise  # the outbox retries; the next run writes the missing rows again
            await state.fail(conn, ctx, result.up, result.run, Failure.of("EUR-ING-1019"))


# ------------------------------------------------------------------------------------------------------ deleted


async def on_deleted(event: OutboxEvent, ctx: TenantContext, conn: Conn) -> None:
    """eurus.dataset.document.deleted.v1, on the short path: tombstone and rows go in one transaction (D-7e)."""
    d = event.data
    if not is_uuid(d.get("datasetId")) or not is_uuid(d.get("documentId")):
        raise PermanentError("the deleted event is missing datasetId or documentId")
    await state.delete_document(conn, d["datasetId"], d["documentId"])
