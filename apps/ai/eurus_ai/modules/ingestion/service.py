"""Turns an uploaded document into searchable chunks: fetch, parse, chunk, embed, store, announce."""

import asyncio
import hashlib
import logging
import re
import uuid
from pathlib import Path

from psycopg import AsyncConnection, sql

from eurus_ai.chassis.db import get_db
from eurus_ai.chassis.ids import deterministic_id
from eurus_ai.chassis.outbox import OutboxEvent, Writer, publish
from eurus_ai.chassis.settings import get_platform_settings
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.chassis.tenant_schema import ensure_tenant_tables
from eurus_ai.modules import gateway

from .chunk import Chunk, chunk_document
from .parse import ParseError, parse

log = logging.getLogger("eurus_ai.ingestion")
EMBED_BATCH = 64
UPLOADED = "eurus.dataset.document.uploaded.v1"
_KEY = re.compile(r"^[A-Za-z0-9._/-]+$")


class IngestError(Exception):
    def __init__(self, code: str, step: str, detail: str) -> None:
        super().__init__(detail)
        self.code, self.step = code, step


MAX_CHUNKS = 2000  # per document: a budget on embedding calls and storage


def _read_object(org_key: str, key: str) -> bytes:
    """Reads a stored file. The key must belong to the event's own tenant and stay inside the object directory."""
    root = Path(get_platform_settings().object_dir).resolve()
    path = (root / key).resolve()
    if not _KEY.match(key) or not key.startswith(f"t-{org_key}/") or root not in path.parents:
        raise ValueError("invalid object key")
    return path.read_bytes()


def _indexed_text(c: Chunk) -> str:
    return f"{c.heading}\n\n{c.content}"


async def handle_uploaded(event: OutboxEvent) -> Writer:
    """Phase 1 (no transaction): do the work. Returns the writer that stores the outcome."""
    d = event.data
    ctx = TenantContext.system(event.org_key, "ingestion")  # rejects an invalid org key
    try:
        document_id, dataset_id = str(uuid.UUID(d["documentId"])), str(uuid.UUID(d["datasetId"]))
        version = int(d.get("contentVersion", 1))
        d["title"], d["objectKey"], d["docType"]  # noqa: B018  (required fields)
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError(f"malformed upload event: {exc!r}") from exc
    base = {"datasetId": dataset_id, "documentId": document_id}
    subject = f"{event.org_key}/document/{document_id}"

    try:
        chunks, vectors, model = await _process(event.org_key, d)
    except IngestError as err:
        # `err` is unbound once this block ends, so keep what the writer needs.
        error_code, error_step = err.code, err.step
        log.warning("ingestion failed document=%s step=%s code=%s: %s", document_id, error_step, error_code, err)

        async def write_failure(conn: AsyncConnection) -> None:
            await publish(
                conn,
                org_key=event.org_key,
                type="eurus.ingestion.document.failed.v1",
                subject=subject,
                data={**base, "errorCode": error_code, "step": error_step},
            )

        return write_failure

    await ensure_tenant_tables(get_db(), ctx)

    async def write_success(conn: AsyncConnection) -> None:
        await conn.execute(
            sql.SQL("SET LOCAL search_path TO {}, platform, public").format(sql.Identifier(ctx.postgres_schema))
        )
        # Re-processing replaces the document's chunks for this content version.
        await conn.execute("DELETE FROM chunks WHERE document_id = %s AND content_version = %s", (document_id, version))
        async with conn.cursor() as cur:
            await cur.executemany(
                """INSERT INTO chunks (chunk_id, dataset_id, document_id, content_version, seq, title, heading,
                                       section_path, content, content_tokens, page_from, page_to, content_hash)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (
                        deterministic_id(document_id, version, c.seq),
                        dataset_id,
                        document_id,
                        version,
                        c.seq,
                        d["title"],
                        c.heading,
                        list(c.section_path),
                        c.content,
                        c.tokens,
                        c.page_from,
                        c.page_to,
                        hashlib.sha256(c.content.encode()).hexdigest(),
                    )
                    for c in chunks
                ],
            )
            await cur.executemany(
                "INSERT INTO chunk_embeddings (chunk_id, embedding_model, embedding) VALUES (%s, %s, %s::vector)",
                [
                    (deterministic_id(document_id, version, c.seq), model, _vector_literal(v))
                    for c, v in zip(chunks, vectors, strict=True)
                ],
            )
        await publish(
            conn,
            org_key=event.org_key,
            type="eurus.ingestion.document.indexed.v1",
            subject=subject,
            data={**base, "chunkCount": len(chunks), "status": "indexed"},
        )

    return write_success


async def _process(org_key: str, d: dict) -> tuple[list[Chunk], list[list[float]], str]:
    try:
        data = await asyncio.to_thread(_read_object, org_key, d["objectKey"])
    except (OSError, ValueError, KeyError) as exc:
        raise IngestError("EUR-ING-1001", "fetch", f"cannot read the stored file: {exc}") from exc
    try:
        pages = await asyncio.to_thread(parse, d["docType"], data)
    except ParseError as exc:
        raise IngestError("EUR-ING-1002", "parse", str(exc)) from exc
    chunks = await asyncio.to_thread(chunk_document, d["title"], pages)
    if not chunks:
        raise IngestError("EUR-ING-1003", "parse", "the document contains no text")
    if len(chunks) > MAX_CHUNKS:
        raise IngestError("EUR-ING-1006", "chunk", f"the document has {len(chunks)} chunks; the limit is {MAX_CHUNKS}")
    try:
        vectors: list[list[float]] = []
        model = ""
        for i in range(0, len(chunks), EMBED_BATCH):
            result = await gateway.embed(
                gateway.ModelClass.EMBED_DEFAULT, [_indexed_text(c) for c in chunks[i : i + EMBED_BATCH]]
            )
            vectors.extend(result.vectors)
            model = result.model
    except Exception as exc:
        raise IngestError("EUR-ING-1004", "embed", f"embedding failed: {exc}") from exc
    return chunks, vectors, model


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in vector) + "]"


async def on_dead(event: OutboxEvent, conn: AsyncConnection) -> None:
    """The upload event kept failing after retries: record a final outcome so the document is not left 'indexing'."""
    d = event.data
    try:
        ids = {"datasetId": str(uuid.UUID(d["datasetId"])), "documentId": str(uuid.UUID(d["documentId"]))}
    except (KeyError, ValueError, TypeError):
        return  # nothing sensible to report for a malformed event
    await publish(
        conn,
        org_key=event.org_key,
        type="eurus.ingestion.document.failed.v1",
        subject=f"{event.org_key}/document/{ids['documentId']}",
        data={**ids, "errorCode": "EUR-ING-1005", "step": "write"},
    )


CONSUMERS = [("ingestion", [UPLOADED], handle_uploaded, on_dead)]
