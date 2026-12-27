"""The hourly safety net (step 7 design, section 15; decision D-7e; A6 of the step 8 design).

For every active tenant whose AI tables are ready, one short transaction each:
  - remove chunks of versions that are neither active nor being written by a running job, older than an hour (only a
    bug or a crash at the worst moment leaves them, but they would sit in the vector index for ever);
  - build the vector index of any embedding space still `building` (its first build failed, or was interrupted).
One worker replica runs it at a time (the job's lock, chassis/jobs.py). A tenant that fails is logged and skipped.
"""

import logging

from eurus_ai.chassis.tenant import TenantContext

from . import runtime, spaces, state

log = logging.getLogger("eurus_ai.ingestion")


async def sweep(chassis) -> dict[str, int]:
    db = chassis.db
    rows = await db.platform_query("SELECT org_key, org_id::text AS org_id FROM platform.orgs WHERE status = 'active'")
    removed = 0
    indexes = 0
    for r in rows:
        if not chassis.migrator.is_ready(r["org_key"]):
            continue
        ctx = TenantContext.for_job(r["org_key"], r["org_id"], "ingestion-sweep")
        try:
            async with db.tenant_tx(ctx) as tx:
                s = runtime.current().settings
                removed += await state.sweep_leftovers(tx, s.sweep_leftover_age_s, s.sweep_batch)
                pending = await (
                    await tx.execute(
                        "SELECT embedding_space_id, compatibility_key, model_class, dims, index_name, status"
                        " FROM embedding_spaces WHERE status = 'building'"
                    )
                ).fetchall()
            for p in pending:
                if await spaces.ensure_space_index(db, ctx, spaces.space_from_row(p)):
                    indexes += 1
        except Exception as err:  # noqa: BLE001 - one tenant's problem must not stop the sweep of the others
            log.warning("ingestion sweep skipped tenant %s: %s", r["org_key"], type(err).__name__)
    return {"removedChunks": removed, "indexesBuilt": indexes}
