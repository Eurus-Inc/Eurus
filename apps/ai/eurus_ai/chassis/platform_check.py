"""Are the control plane's platform tables there, with the columns this app uses? (decision 0015, D-5e)

Only the control chassis creates platform tables (R7): two writers of the same tables would mean two sets of rules that
drift. So the AI plane never creates them; it checks them at start-up and in readiness. If the control plane has not
started yet (or runs an older release without the lease columns), the AI plane stays "not ready" and checks again every
few seconds, instead of failing later on a missing column.
"""

from eurus_ai.chassis.db import Database

REQUIRED: dict[str, tuple[str, ...]] = {
    "orgs": ("org_id", "org_key", "status"),
    "outbox": ("id", "org_key", "type", "subject", "data", "created_at"),
    "outbox_consumers": ("name", "types", "updated_at"),
    "outbox_deliveries": (
        "consumer",
        "event_id",
        "state",
        "attempts",
        "available_at",
        "last_error",
        "created_at",
        "applied_at",
        # The lease path (D-5d), added by the control chassis in step 5.
        "claim_token",
        "claimed_by",
        "claimed_at",
    ),
}


async def missing_platform_columns(db: Database) -> list[str]:
    """'table.column' for every required column that does not exist. Empty means the platform is ready."""
    rows = await db.platform_query(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'platform'"
    )
    present = {(r["table_name"], r["column_name"]) for r in rows}
    return [f"platform.{t}.{c}" for t, cols in REQUIRED.items() for c in cols if (t, c) not in present]
