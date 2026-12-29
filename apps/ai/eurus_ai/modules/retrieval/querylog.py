"""Writing the query log, and the retention sweep (step 8 design, section 8.2; decision D-8l).

The row is written AFTER the answer has been handed back: `submit` starts the write as a background task, so a search
never waits for its own log row and still answers by its deadline (rule R12). The write has its own short limit
(EURUS_RETRIEVAL_QUERY_LOG_WRITE_TIMEOUT_MS, 200 ms). A failed write is a warning, never a failed search: the person
asked a question, not for a log row. The price: a row being written when the process stops is lost.

The sweep deletes rows older than EURUS_RETRIEVAL_QUERY_LOG_RETENTION_DAYS (30) in batches, for every tenant, one
worker replica at a time.
"""

import asyncio
import json
import logging
from dataclasses import dataclass

from eurus_ai.chassis.db import Database
from eurus_ai.chassis.tenant import TenantContext

log = logging.getLogger("eurus_ai.retrieval")

SWEEP_BATCH = 5000

# Writes still running. A reference is kept until each one ends: the event loop itself holds only a weak one, and a
# task nobody references can be collected before it has run.
_pending: set[asyncio.Task] = set()


@dataclass(frozen=True, slots=True)
class QueryLogRow:
    query_id: str
    origin: str
    actor_sub: str | None
    turn_id: str | None
    query_text: str
    dataset_ids: list[str]
    mode: str
    top_k: int
    min_relevance: float | None
    result_count: int
    no_context_reason: str | None
    error_code: str | None
    result_chunk_ids: list[str]
    result_scores: list[float]
    degraded: list[str]
    diagnostics: dict
    total_ms: int


def submit(db: Database, ctx: TenantContext, row: QueryLogRow, limit_ms: int) -> None:
    """Writes the row in the background; returns at once."""
    task = asyncio.get_running_loop().create_task(write(db, ctx, row, limit_ms))
    _pending.add(task)
    task.add_done_callback(_pending.discard)


async def flush() -> None:
    """Waits for every write still running (tests, and a clean stop)."""
    while _pending:
        await asyncio.gather(*list(_pending), return_exceptions=True)


async def write(db: Database, ctx: TenantContext, row: QueryLogRow, limit_ms: int) -> bool:
    """True when written. Never raises (except when the task itself is cancelled)."""
    try:
        async with asyncio.timeout(limit_ms / 1000):
            async with db.tenant_tx(ctx, timeout_s=limit_ms / 1000) as tx:
                await tx.execute("SELECT set_config('statement_timeout', %s, true)", (f"{limit_ms}ms",))
                await tx.execute(
                    """INSERT INTO retrieval_query_logs
                         (query_id, origin, actor_sub, turn_id, query_text, dataset_ids, mode, top_k, min_relevance,
                          result_count, no_context_reason, error_code, result_chunk_ids, result_scores, degraded,
                          diagnostics, total_ms)
                       VALUES (%s, %s, %s, %s, %s, %s::uuid[], %s, %s, %s, %s, %s, %s, %s::uuid[], %s::real[],
                               %s::text[], %s::jsonb, %s)""",
                    (
                        row.query_id,
                        row.origin,
                        row.actor_sub,
                        row.turn_id,
                        row.query_text,
                        row.dataset_ids,
                        row.mode,
                        row.top_k,
                        row.min_relevance,
                        row.result_count,
                        row.no_context_reason,
                        row.error_code,
                        row.result_chunk_ids,
                        row.result_scores,
                        row.degraded,
                        json.dumps(row.diagnostics),
                        row.total_ms,
                    ),
                )
        return True
    except Exception as err:  # noqa: BLE001 - a log row must never fail the search (see the module docstring)
        log.warning(
            "the query log row could not be written: %s",
            type(err).__name__,
            extra={"fields": {"query_id": row.query_id, "error_code": row.error_code}},
        )
        return False


async def sweep(chassis, retention_days: int) -> dict[str, int]:
    """Deletes rows older than `retention_days` for every active tenant whose AI tables are ready. A tenant that fails
    is logged and skipped, so one broken schema never stops the others."""
    db = chassis.db
    rows = await db.platform_query("SELECT org_key, org_id::text AS org_id FROM platform.orgs WHERE status = 'active'")
    deleted = 0
    for r in rows:
        if not chassis.migrator.is_ready(r["org_key"]):
            continue
        ctx = TenantContext.for_job(r["org_key"], r["org_id"], "retrieval-querylog-sweep")
        try:
            while True:
                async with db.tenant_tx(ctx) as tx:
                    cur = await tx.execute(
                        """DELETE FROM retrieval_query_logs
                            WHERE query_id IN (SELECT query_id FROM retrieval_query_logs
                                                WHERE ts < now() - make_interval(days => %s) LIMIT %s)""",
                        (retention_days, SWEEP_BATCH),
                    )
                    n = cur.rowcount
                deleted += n
                if n < SWEEP_BATCH:
                    break
        except Exception as err:  # noqa: BLE001 - see the docstring
            log.warning("query log sweep skipped tenant %s: %s", r["org_key"], type(err).__name__)
    return {"deletedQueryLogs": deleted}
