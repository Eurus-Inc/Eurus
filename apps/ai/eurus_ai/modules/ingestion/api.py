"""Read-only routes of the ingestion module (step 7 design, section 16.3; decision D-7s). Prefix: /api/v1/ingestion.

So an admin can see what happened to a document: its jobs (attempts, stages, timings, error code), its active chunks
(the chunk inspector) and its processing log. Nothing can be changed here: retry, cancel and reprocess wait for the web
app. Only OrgAdmin, Admin and DatasetAdmin may read them (the permission table). Everything is read inside the token's
tenant schema, so another tenant's document is simply "not found".
"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request

from eurus_ai.chassis.auth import AuthContext, require, tenant_of
from eurus_ai.chassis.errors import Problem

from .errors import NOT_FOUND

router = APIRouter(prefix="/api/v1/ingestion", tags=["ingestion"])


def _not_found(what: str) -> Problem:
    return Problem(404, NOT_FOUND, f"{what} not found")


def _job(r: dict) -> dict:
    return {
        "jobId": str(r["job_id"]),
        "documentId": str(r["document_id"]),
        "datasetId": str(r["dataset_id"]),
        "attempt": r["attempt"],
        "indexVersion": r["index_version"],
        "status": r["status"],
        "stage": r["stage"],
        "progress": r["progress"],
        "runs": r["runs"],
        "chunkCount": r["chunk_count"],
        "steps": r["steps"],
        "errorCode": r["error_code"],
        "startedAt": r["started_at"].isoformat(),
        "endedAt": r["ended_at"].isoformat() if r["ended_at"] else None,
    }


_JOB_COLUMNS = (
    "job_id, document_id, dataset_id, attempt, index_version, status, stage, progress, runs, chunk_count, steps,"
    " error_code, started_at, ended_at"
)


@router.get("/jobs")
async def list_jobs(
    request: Request,
    auth: Annotated[AuthContext, Depends(require("ingestion.jobs.read"))],
    document_id: Annotated[UUID, Query(alias="documentId")],
) -> dict:
    async with request.app.state.chassis.db.tenant_tx(tenant_of(auth)) as tx:
        rows = await (
            await tx.execute(
                f"SELECT {_JOB_COLUMNS} FROM ingestion_jobs WHERE document_id = %s ORDER BY started_at DESC LIMIT 50",
                (document_id,),
            )
        ).fetchall()
    if not rows:
        raise _not_found("Document")
    return {"items": [_job(r) for r in rows]}


@router.get("/jobs/{jobId}")
async def get_job(
    request: Request,
    auth: Annotated[AuthContext, Depends(require("ingestion.jobs.read"))],
    job_id: Annotated[UUID, Path(alias="jobId")],
) -> dict:
    async with request.app.state.chassis.db.tenant_tx(tenant_of(auth)) as tx:
        row = await (
            await tx.execute(f"SELECT {_JOB_COLUMNS} FROM ingestion_jobs WHERE job_id = %s", (job_id,))
        ).fetchone()
    if row is None:
        raise _not_found("Job")
    return _job(row)


@router.get("/documents/{documentId}/chunks")
async def list_chunks(
    request: Request,
    auth: Annotated[AuthContext, Depends(require("ingestion.chunks.read"))],
    document_id: Annotated[UUID, Path(alias="documentId")],
    after: Annotated[int, Query(ge=-1)] = -1,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> dict:
    """The ACTIVE version's chunks in order. `after` is the last `seq` of the previous page (keyset paging)."""
    async with request.app.state.chassis.db.tenant_tx(tenant_of(auth)) as tx:
        state = await (
            await tx.execute(
                "SELECT status, active_index_version FROM document_index_states WHERE document_id = %s",
                (document_id,),
            )
        ).fetchone()
        if state is None or state["status"] == "deleted":
            raise _not_found("Document")
        rows = await (
            await tx.execute(
                """SELECT seq, kind, heading, content, content_tokens, section_path, page_from, page_to,
                          overlap_prefix_tokens
                     FROM chunks
                    WHERE document_id = %s AND index_version = %s AND seq > %s
                    ORDER BY seq LIMIT %s""",
                (document_id, state["active_index_version"], after, limit + 1),
            )
        ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "items": [
            {
                "seq": r["seq"],
                "kind": r["kind"],
                "heading": r["heading"],
                "content": r["content"],
                "tokens": r["content_tokens"],
                "sectionPath": list(r["section_path"]),
                "pages": {"from": r["page_from"], "to": r["page_to"]} if r["page_from"] is not None else None,
                "overlapPrefixTokens": r["overlap_prefix_tokens"],
            }
            for r in rows
        ],
        "nextAfter": rows[-1]["seq"] if more else None,
    }


@router.get("/documents/{documentId}/logs")
async def list_logs(
    request: Request,
    auth: Annotated[AuthContext, Depends(require("ingestion.logs.read"))],
    document_id: Annotated[UUID, Path(alias="documentId")],
    level: Literal["info", "warn", "error"] | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> dict:
    async with request.app.state.chassis.db.tenant_tx(tenant_of(auth)) as tx:
        known = await (
            await tx.execute("SELECT 1 FROM document_index_states WHERE document_id = %s", (document_id,))
        ).fetchone()
        if known is None:
            raise _not_found("Document")
        rows = await (
            await tx.execute(
                """SELECT ts, step, level, code, message, details, index_version, job_id
                     FROM document_processing_log
                    WHERE document_id = %s AND (%s::text IS NULL OR level = %s)
                    ORDER BY ts DESC, log_id DESC LIMIT %s""",
                (document_id, level, level, limit),
            )
        ).fetchall()
    return {
        "items": [
            {
                "ts": r["ts"].isoformat(),
                "step": r["step"],
                "level": r["level"],
                "code": r["code"],
                "message": r["message"],
                "details": r["details"],
                "indexVersion": r["index_version"],
                "jobId": str(r["job_id"]) if r["job_id"] else None,
            }
            for r in rows
        ]
    }
