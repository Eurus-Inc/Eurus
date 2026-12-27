"""Every SQL statement on ingestion's tables (step 7 design, sections 8, 9 and 15).

The rules these statements keep, and where:
  - FENCE (I3, I4): every write first locks the document's state row and checks two things: the document is not
    deleted (the tombstone), and this attempt is still the newest one. A batch write takes the lock FOR SHARE
    (batches of one run do not block each other); the switch, a failure and a delete take it FOR UPDATE.
  - VISIBILITY (I2): chunks are written under a new index version that no reader looks at. The switch moves the
    `active_index_version` pointer in one short transaction, after checking that every chunk and every vector of that
    version is there, and deletes every other version of the document in the same transaction.
  - EXACTLY ONE ANSWER (I11): the switch and the failure publish their event in the transaction that makes it true.
  - NO CONTENT IN LOGS (I12): the processing log gets a code and a fixed message; numbers go in `details`.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from eurus_ai.chassis import outbox
from eurus_ai.chassis.db import Conn
from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.tenant import TenantContext

from .errors import Failure

# Chunk ids are uuid5 of (document, index version, ordinal) in this namespace, so a rerun of the same attempt writes the
# same rows again instead of adding new ones (I5).
CHUNK_NAMESPACE = uuid.UUID("6f3c1d2e-7a4b-5c6d-8e9f-0a1b2c3d4e5f")

INDEXED = "eurus.ingestion.document.indexed.v1"
FAILED = "eurus.ingestion.document.failed.v1"


def chunk_id(document_id: str, index_version: int, seq: int) -> str:
    return str(uuid.uuid5(CHUNK_NAMESPACE, f"{document_id}/{index_version}/{seq}"))


@dataclass(frozen=True, slots=True)
class Upload:
    """The fields of an uploaded.v1 event that ingestion uses, already checked."""

    dataset_id: str
    document_id: str
    attempt: int
    doc_type: str
    title: str
    object_key: str


@dataclass(frozen=True, slots=True)
class Stop:
    """Nothing to do for this delivery."""

    reason: Literal["deleted", "superseded", "done"]


@dataclass(frozen=True, slots=True)
class Run:
    job_id: str
    index_version: int
    runs: int
    parse_crashes: int


# ------------------------------------------------------------------------------------------------------ processing log


async def log_event(
    tx: Conn,
    document_id: str,
    step: str,
    level: str,
    code: str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    index_version: int | None = None,
    job_id: str | None = None,
) -> None:
    await tx.execute(
        """INSERT INTO document_processing_log
             (log_id, document_id, index_version, job_id, step, level, code, message, details)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (uuid7(), document_id, index_version, job_id, step, level, code, message[:500], json.dumps(details or {})),
    )


# ------------------------------------------------------------------------------------------------------ begin run


async def begin_run(tx: Conn, up: Upload, worker: str) -> Stop | Run:
    """Under the state row's lock: is this delivery still wanted, and under which index version does it write?"""
    await tx.execute(
        """INSERT INTO document_index_states (document_id, dataset_id, title, status, latest_attempt)
           VALUES (%s, %s, %s, 'indexing', 0) ON CONFLICT (document_id) DO NOTHING""",
        (up.document_id, up.dataset_id, up.title),
    )
    st = await (
        await tx.execute(
            "SELECT status, latest_attempt, last_index_version FROM document_index_states"
            " WHERE document_id = %s FOR UPDATE",
            (up.document_id,),
        )
    ).fetchone()
    assert st is not None
    if st["status"] == "deleted":
        return Stop("deleted")
    if st["latest_attempt"] > up.attempt:
        return Stop("superseded")
    job = await (
        await tx.execute(
            "SELECT job_id::text AS job_id, status, index_version, runs, parse_crashes FROM ingestion_jobs"
            " WHERE document_id = %s AND attempt = %s FOR UPDATE",
            (up.document_id, up.attempt),
        )
    ).fetchone()
    if job is not None:
        if job["status"] != "running":
            return Stop("done")  # this attempt already ended: a redelivery after success, nothing to redo (I5)
        await tx.execute(
            "UPDATE ingestion_jobs SET runs = runs + 1, stage = 'fetching', worker = %s WHERE job_id = %s",
            (worker, job["job_id"]),
        )
        return Run(job["job_id"], job["index_version"], job["runs"] + 1, job["parse_crashes"])

    version = st["last_index_version"] + 1
    job_id = uuid7()
    # An older attempt that is still running loses: its next write sees the fence and stops.
    await tx.execute(
        "UPDATE ingestion_jobs SET status = 'superseded', ended_at = now()"
        " WHERE document_id = %s AND status = 'running' AND attempt < %s",
        (up.document_id, up.attempt),
    )
    await tx.execute(
        """INSERT INTO ingestion_jobs (job_id, document_id, dataset_id, attempt, index_version, status, stage, worker)
           VALUES (%s, %s, %s, %s, %s, 'running', 'fetching', %s)""",
        (job_id, up.document_id, up.dataset_id, up.attempt, version, worker),
    )
    await tx.execute(
        """UPDATE document_index_states
              SET latest_attempt = %s, last_index_version = %s, status = 'indexing', title = %s, dataset_id = %s,
                  updated_at = now()
            WHERE document_id = %s""",
        (up.attempt, version, up.title, up.dataset_id, up.document_id),
    )
    await log_event(
        tx,
        up.document_id,
        "fetch",
        "info",
        "ING-RUN-STARTED",
        "Indexing started",
        details={"attempt": up.attempt},
        index_version=version,
        job_id=job_id,
    )
    return Run(job_id, version, 1, 0)


async def set_stage(tx: Conn, job_id: str, stage: str, progress: int) -> None:
    await tx.execute(
        "UPDATE ingestion_jobs SET stage = %s, progress = GREATEST(progress, %s)"
        " WHERE job_id = %s AND status = 'running'",
        (stage, progress, job_id),
    )


async def count_parse_crash(tx: Conn, job_id: str) -> int:
    """Records one crash or timeout of the parser for this attempt; returns how many there have been."""
    row = await (
        await tx.execute(
            "UPDATE ingestion_jobs SET parse_crashes = parse_crashes + 1 WHERE job_id = %s RETURNING parse_crashes",
            (job_id,),
        )
    ).fetchone()
    return row["parse_crashes"] if row else 0


async def still_current(tx: Conn, up: Upload, job_id: str, *, lock: str) -> bool:
    """The fence: the document is not deleted, this attempt is the newest, and its job is still running."""
    row = await (
        await tx.execute(
            f"""SELECT s.status, s.latest_attempt, j.status AS job_status
                  FROM document_index_states s JOIN ingestion_jobs j ON j.job_id = %s
                 WHERE s.document_id = %s FOR {lock} OF s""",
            (job_id, up.document_id),
        )
    ).fetchone()
    return (
        row is not None
        and row["status"] != "deleted"
        and row["latest_attempt"] == up.attempt
        and row["job_status"] == "running"
    )


# ------------------------------------------------------------------------------------------------------ batches


async def reusable_vectors(tx: Conn, space_id: str, hashes: list[str]) -> dict[str, str]:
    """Vectors already made for the same text in the same space in this tenant (D-7q): content hash -> vector text."""
    if not hashes:
        return {}
    rows = await (
        await tx.execute(
            """SELECT DISTINCT ON (c.content_hash) c.content_hash, e.embedding::text AS embedding
                 FROM chunks c
                 JOIN chunk_embeddings e ON e.chunk_id = c.chunk_id AND e.embedding_space_id = %s
                WHERE c.content_hash = ANY(%s)""",
            (space_id, hashes),
        )
    ).fetchall()
    return {r["content_hash"]: r["embedding"] for r in rows}


async def write_batch(
    tx: Conn, up: Upload, run: Run, space_id: str, rows: list[dict[str, Any]], vectors: list[str], progress: int
) -> bool:
    """Writes one batch of chunks and their vectors under the run's index version. False: fenced, nothing written."""
    if not await still_current(tx, up, run.job_id, lock="SHARE"):
        return False
    cur = tx.cursor()
    await cur.executemany(
        """INSERT INTO chunks (chunk_id, dataset_id, document_id, index_version, content_version, seq, kind, heading,
                               content, content_tokens, section_path, section_id, page_from, page_to, page_offsets,
                               char_start, char_end, overlap_prefix_tokens, language, fts_config, content_hash,
                               metadata)
           VALUES (%(chunk_id)s, %(dataset_id)s, %(document_id)s, %(index_version)s, 1, %(seq)s, %(kind)s, %(heading)s,
                   %(content)s, %(content_tokens)s, %(section_path)s, %(section_id)s, %(page_from)s, %(page_to)s,
                   %(page_offsets)s, %(char_start)s, %(char_end)s, %(overlap_prefix_tokens)s, %(language)s,
                   %(fts_config)s::regconfig, %(content_hash)s, %(metadata)s)
           ON CONFLICT (chunk_id) DO UPDATE SET
             kind = EXCLUDED.kind, heading = EXCLUDED.heading, content = EXCLUDED.content,
             content_tokens = EXCLUDED.content_tokens, section_path = EXCLUDED.section_path,
             section_id = EXCLUDED.section_id, page_from = EXCLUDED.page_from, page_to = EXCLUDED.page_to,
             page_offsets = EXCLUDED.page_offsets, char_start = EXCLUDED.char_start, char_end = EXCLUDED.char_end,
             overlap_prefix_tokens = EXCLUDED.overlap_prefix_tokens, language = EXCLUDED.language,
             fts_config = EXCLUDED.fts_config, content_hash = EXCLUDED.content_hash, metadata = EXCLUDED.metadata""",
        rows,
    )
    await cur.executemany(
        """INSERT INTO chunk_embeddings (chunk_id, embedding_space_id, dataset_id, embedding)
           VALUES (%s, %s, %s, %s::halfvec)
           ON CONFLICT (chunk_id, embedding_space_id) DO UPDATE SET embedding = EXCLUDED.embedding""",
        [(r["chunk_id"], space_id, up.dataset_id, v) for r, v in zip(rows, vectors, strict=True)],
    )
    await set_stage(tx, run.job_id, "embedding", progress)
    return True


# ------------------------------------------------------------------------------------------------------ the answers


@dataclass(frozen=True, slots=True)
class Indexed:
    """What the switch needs: everything compute learnt about the new version."""

    run: Run
    space_id: str
    chunk_count: int
    token_count: int
    page_count: int | None
    partial: bool
    warnings: list[str]
    input_sha256: str
    parser: str
    chunker: str
    settings_hash: str
    details: dict[str, Any]


async def count_version(tx: Conn, document_id: str, version: int, space_id: str, expected: int) -> tuple[int, int]:
    """(chunks, vectors) of one index version, counting only the ordinals this run wrote (seq < expected)."""
    row = await (
        await tx.execute(
            """SELECT count(*)::int AS chunks, count(e.chunk_id)::int AS vectors
                 FROM chunks c
                 LEFT JOIN chunk_embeddings e ON e.chunk_id = c.chunk_id AND e.embedding_space_id = %s
                WHERE c.document_id = %s AND c.index_version = %s AND c.seq < %s""",
            (space_id, document_id, version, expected),
        )
    ).fetchone()
    return (row["chunks"], row["vectors"]) if row else (0, 0)


async def switch(tx: Conn, ctx: TenantContext, up: Upload, ix: Indexed) -> bool:
    """Makes the new version the one readers see, and answers `indexed`. False: fenced (nothing changed).

    Raises CountMismatch when rows are missing (a lost batch): the outbox retries and the next run writes them again.
    """
    run = ix.run
    if not await still_current(tx, up, run.job_id, lock="UPDATE"):
        await _supersede(tx, run.job_id)
        return False
    # Rows beyond this run's chunk count can only come from an earlier run of this attempt with other settings.
    await tx.execute(
        "DELETE FROM chunks WHERE document_id = %s AND index_version = %s AND seq >= %s",
        (up.document_id, run.index_version, ix.chunk_count),
    )
    found = await count_version(tx, up.document_id, run.index_version, ix.space_id, ix.chunk_count)
    if found != (ix.chunk_count, ix.chunk_count):
        raise CountMismatch(f"expected {ix.chunk_count} chunks and vectors, found {found}")
    status = "partially_indexed" if ix.partial else "indexed"
    await tx.execute(
        """UPDATE document_index_states
              SET status = %s, active_index_version = %s, embedding_space_id = %s, chunk_count = %s, token_count = %s,
                  page_count = %s, warning_count = %s, input_sha256 = %s, parser_version = %s, chunker_version = %s,
                  settings_hash = %s, error_code = NULL, indexed_at = now(), updated_at = now()
            WHERE document_id = %s""",
        (
            status,
            run.index_version,
            ix.space_id,
            ix.chunk_count,
            ix.token_count,
            ix.page_count,
            len(ix.warnings),
            ix.input_sha256,
            ix.parser,
            ix.chunker,
            ix.settings_hash,
            up.document_id,
        ),
    )
    # Every other version of this document: the previous active one and the leftovers of dead runs.
    await tx.execute(
        "DELETE FROM chunks WHERE document_id = %s AND index_version <> %s", (up.document_id, run.index_version)
    )
    await tx.execute(
        """UPDATE ingestion_jobs
              SET status = %s, stage = 'indexing', progress = 100, chunk_count = %s, ended_at = now(), steps = %s
            WHERE job_id = %s""",
        (
            "partially_succeeded" if ix.partial else "succeeded",
            ix.chunk_count,
            json.dumps([ix.details]),
            run.job_id,
        ),
    )
    for code in ix.warnings:
        await log_event(
            tx,
            up.document_id,
            "parse",
            "warn",
            code,
            WARNING_MESSAGES.get(code, "A warning was recorded"),
            details=ix.details.get("warningDetails", {}).get(code),
            index_version=run.index_version,
            job_id=run.job_id,
        )
    await log_event(
        tx,
        up.document_id,
        "index",
        "info",
        "ING-INDEXED",
        "The document is searchable" if not ix.partial else "The document is searchable, except some pages",
        details={"chunks": ix.chunk_count, "tokens": ix.token_count, "pages": ix.page_count},
        index_version=run.index_version,
        job_id=run.job_id,
    )
    await outbox.publish(
        tx,
        org_key=ctx.org_key,
        type=INDEXED,
        subject=f"{ctx.org_key}/document/{up.document_id}",
        data={
            "datasetId": up.dataset_id,
            "documentId": up.document_id,
            "attempt": up.attempt,
            "chunkCount": ix.chunk_count,
            "status": status,
        },
    )
    return True


async def fail(tx: Conn, ctx: TenantContext, up: Upload, run: Run, failure: Failure) -> bool:
    """Answers `failed` for this attempt. False: fenced (a newer attempt or a delete won), nothing changed."""
    if not await still_current(tx, up, run.job_id, lock="UPDATE"):
        await _supersede(tx, run.job_id)
        return False
    await tx.execute(
        """UPDATE document_index_states
              SET status = 'failed', active_index_version = NULL, chunk_count = 0, error_code = %s, updated_at = now()
            WHERE document_id = %s""",
        (failure.code, up.document_id),
    )
    # A failed document is not searchable, and nothing it wrote is kept (MBD: "failed clears the active version").
    await tx.execute("DELETE FROM chunks WHERE document_id = %s", (up.document_id,))
    await tx.execute(
        "UPDATE ingestion_jobs SET status = 'failed', error_code = %s, ended_at = now() WHERE job_id = %s",
        (failure.code, run.job_id),
    )
    await log_event(
        tx,
        up.document_id,
        failure.step if failure.step != "write" else "index",
        "error",
        failure.code,
        failure.message,
        index_version=run.index_version,
        job_id=run.job_id,
    )
    await outbox.publish(
        tx,
        org_key=ctx.org_key,
        type=FAILED,
        subject=f"{ctx.org_key}/document/{up.document_id}",
        data={
            "datasetId": up.dataset_id,
            "documentId": up.document_id,
            "attempt": up.attempt,
            "errorCode": failure.code,
            "step": failure.step,
        },
    )
    return True


async def _supersede(tx: Conn, job_id: str) -> None:
    await tx.execute(
        "UPDATE ingestion_jobs SET status = 'superseded', ended_at = now() WHERE job_id = %s AND status = 'running'",
        (job_id,),
    )


class CountMismatch(Exception):
    """The switch found fewer rows than the run wrote: a batch was lost. The run is retried."""


WARNING_MESSAGES = {
    "ING-PDF-PAGES-NEED-OCR": "Some pages are images without text and were not indexed (OCR is not available yet)",
    "ING-PDF-PAGE-UNREADABLE": "Some pages use fonts without a character map; their text was dropped",
    "ING-PDF-FURNITURE-REMOVED": "Page headers and footers were removed",
    "ING-EMBED-RETRIED": "The embedding service asked us to wait; the request was retried",
}


# ------------------------------------------------------------------------------------------------------ delete


async def delete_document(tx: Conn, dataset_id: str, document_id: str) -> None:
    """The tombstone and the removal, in one transaction (D-7e). A delete that arrives first still leaves a tombstone,
    so the upload event that comes after it does nothing."""
    await tx.execute(
        """INSERT INTO document_index_states (document_id, dataset_id, status, latest_attempt, deleted_at)
           VALUES (%s, %s, 'deleted', 0, now()) ON CONFLICT (document_id) DO NOTHING""",
        (document_id, dataset_id),
    )
    await tx.execute("SELECT 1 FROM document_index_states WHERE document_id = %s FOR UPDATE", (document_id,))
    await tx.execute(
        """UPDATE document_index_states
              SET status = 'deleted', active_index_version = NULL, chunk_count = 0,
                  deleted_at = COALESCE(deleted_at, now()), updated_at = now()
            WHERE document_id = %s""",
        (document_id,),
    )
    removed = await tx.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
    await tx.execute(
        "UPDATE ingestion_jobs SET status = 'cancelled', ended_at = now()"
        " WHERE document_id = %s AND status = 'running'",
        (document_id,),
    )
    await log_event(
        tx,
        document_id,
        "delete",
        "info",
        "ING-DELETED",
        "The document and its index were removed",
        details={"chunks": removed.rowcount},
    )


# ------------------------------------------------------------------------------------------------------ the sweep


async def sweep_leftovers(tx: Conn, older_than_s: int, limit: int) -> int:
    """Chunks of a version that is neither active nor being written by a running job, older than an hour. They can only
    be left behind by a bug or a crash at the worst moment; removing them keeps the vector table clean."""
    cur = await tx.execute(
        """DELETE FROM chunks WHERE chunk_id IN (
             SELECT c.chunk_id FROM chunks c
               JOIN document_index_states s ON s.document_id = c.document_id
              WHERE c.created_at < now() - make_interval(secs => %s)
                AND c.index_version IS DISTINCT FROM s.active_index_version
                AND NOT EXISTS (SELECT 1 FROM ingestion_jobs j
                                 WHERE j.document_id = c.document_id AND j.index_version = c.index_version
                                   AND j.status = 'running')
              LIMIT %s)""",
        (older_than_s, limit),
    )
    return cur.rowcount
