"""Reading and writing the delivery ledger, `chat_deliveries` (migrations.py explains the states; decision 0020).

Every call is one short transaction in the tenant's schema (db.tenant_tx). No transaction is held while a message is
being sent: the row says "attempting" before the send and is settled after it, so a crash in between is visible.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.tenant import TenantContext

from .base import ChannelBinding

log = logging.getLogger("eurus_ai.orchestrator")

SWEEP_BATCH = 1_000


@dataclass(frozen=True, slots=True)
class Part:
    delivery_id: str
    turn_id: str
    chat_id: str
    reply_to: str | None
    part_index: int
    part_count: int
    content: str
    status: str
    attempts: int
    last_error: str | None = None
    due: bool = True  # False while a retry waits for its back-off


_COLUMNS = (
    "delivery_id::text AS delivery_id, turn_id::text AS turn_id, chat_id, reply_to, part_index, part_count, content,"
    " status, attempts, last_error"
)
_DUE = "(retry_not_before IS NULL OR retry_not_before <= now()) AS due"


def _part(row: dict) -> Part:
    return Part(**row)


async def record(
    db,
    ctx: TenantContext,
    *,
    turn_id: str,
    binding: ChannelBinding,
    chat_id: str,
    reply_to: str | None,
    parts: list[str],
) -> list[Part]:
    """Writes every part of one reply as `pending`, before anything is sent."""
    rows: list[Part] = []
    async with db.tenant_tx(ctx) as tx:
        for i, content in enumerate(parts, start=1):
            delivery_id = uuid7()
            await tx.execute(
                """INSERT INTO chat_deliveries
                     (delivery_id, turn_id, channel, account_id, chat_id, reply_to, part_index, part_count, content,
                      status)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending')""",
                (delivery_id, turn_id, binding.channel, binding.account_id, chat_id, reply_to, i, len(parts), content),
            )
            rows.append(Part(delivery_id, turn_id, chat_id, reply_to, i, len(parts), content, "pending", 0))
    return rows


async def mark_attempting(db, ctx: TenantContext, delivery_id: str) -> int:
    """Right before the send. Returns the attempt number (1 for the first send)."""
    async with db.tenant_tx(ctx) as tx:
        cur = await tx.execute(
            """UPDATE chat_deliveries SET status = 'attempting', attempts = attempts + 1, updated_at = now()
                WHERE delivery_id = %s RETURNING attempts""",
            (delivery_id,),
        )
        row = await cur.fetchone()
    return int(row["attempts"]) if row else 0


async def mark_delivered(db, ctx: TenantContext, delivery_id: str, platform_message_id: str | None) -> None:
    async with db.tenant_tx(ctx) as tx:
        await tx.execute(
            """UPDATE chat_deliveries
                  SET status = 'delivered', content = '', platform_message_id = %s, last_error = NULL,
                      retry_not_before = NULL, updated_at = now()
                WHERE delivery_id = %s""",
            (platform_message_id, delivery_id),
        )


async def mark_failed(
    db, ctx: TenantContext, delivery_id: str, error_kind: str, *, give_up: bool, retry_not_before: datetime | None
) -> None:
    """A refused or failed send. `give_up`: the part is abandoned (its text cleared), and so is every later part of
    the same reply, in the same transaction: parts go out in order, so once one is given up the rest must never go,
    not even after a restart (part 3 of 3 alone, to someone who blocked us, helps nobody). Else it waits for a retry."""
    async with db.tenant_tx(ctx) as tx:
        if give_up:
            await tx.execute(
                """UPDATE chat_deliveries
                      SET status = 'abandoned', content = '', last_error = %s, retry_not_before = NULL,
                          updated_at = now()
                    WHERE delivery_id = %s""",
                (error_kind, delivery_id),
            )
            await tx.execute(
                """UPDATE chat_deliveries later
                      SET status = 'abandoned', content = '', retry_not_before = NULL, updated_at = now()
                     FROM chat_deliveries given_up
                    WHERE given_up.delivery_id = %s AND later.turn_id = given_up.turn_id
                      AND later.part_index > given_up.part_index
                      AND later.status IN ('pending','attempting','failed')""",
                (delivery_id,),
            )
        else:
            await tx.execute(
                """UPDATE chat_deliveries
                      SET status = 'failed', last_error = %s, retry_not_before = %s, updated_at = now()
                    WHERE delivery_id = %s""",
                (error_kind, retry_not_before, delivery_id),
            )


async def database_now(db, ctx: TenantContext) -> datetime:
    """The database's clock, so a cut-off compares with `created_at` on the same clock."""
    async with db.tenant_tx(ctx) as tx:
        cur = await tx.execute("SELECT clock_timestamp() AS now")
        row = await cur.fetchone()
    return row["now"]


async def open_parts(
    db, ctx: TenantContext, binding: ChannelBinding, *, stale_after_s: int, created_before: datetime | None = None
) -> list[Part]:
    """The parts of this channel account still to be sent, oldest first, for the recovery after a restart; `due` is
    False for a part still waiting out its back-off. Parts older than `stale_after_s` are abandoned first: an answer
    a day late helps nobody and would only confuse. `created_before` leaves out replies this process recorded since
    it started: their own delivery task sends them, and recovery must not send them a second time."""
    async with db.tenant_tx(ctx) as tx:
        await tx.execute(
            """UPDATE chat_deliveries
                  SET status = 'abandoned', content = '', last_error = 'stale', updated_at = now()
                WHERE channel = %s AND account_id = %s AND status IN ('pending','attempting','failed')
                  AND created_at < now() - make_interval(secs => %s)""",
            (binding.channel, binding.account_id, stale_after_s),
        )
        cur = await tx.execute(
            f"""SELECT {_COLUMNS}, {_DUE} FROM chat_deliveries
                 WHERE channel = %s AND account_id = %s AND status IN ('pending','attempting','failed')
                   AND (%s::timestamptz IS NULL OR created_at < %s::timestamptz)
                 ORDER BY created_at, turn_id, part_index""",
            (binding.channel, binding.account_id, created_before, created_before),
        )
        return [_part(r) for r in await cur.fetchall()]


async def sweep(chassis, retention_days: int, stale_after_s: int) -> dict[str, int]:
    """Abandons parts still open after `stale_after_s` (clearing their text, which is the customer's answer, even
    when the process never restarts), then deletes delivered and abandoned rows older than `retention_days`, for
    every active tenant whose AI tables are ready. A tenant that fails is logged and skipped, so one broken schema
    never stops the others."""
    db = chassis.db
    rows = await db.platform_query("SELECT org_key, org_id::text AS org_id FROM platform.orgs WHERE status = 'active'")
    deleted = 0
    for r in rows:
        if not chassis.migrator.is_ready(r["org_key"]):
            continue
        ctx = TenantContext.for_job(r["org_key"], r["org_id"], "orchestrator-delivery-sweep")
        try:
            async with db.tenant_tx(ctx) as tx:
                await tx.execute(
                    """UPDATE chat_deliveries
                          SET status = 'abandoned', content = '', last_error = 'stale', updated_at = now()
                        WHERE status IN ('pending','attempting','failed')
                          AND created_at < now() - make_interval(secs => %s)""",
                    (stale_after_s,),
                )
            while True:
                async with db.tenant_tx(ctx) as tx:
                    cur = await tx.execute(
                        """DELETE FROM chat_deliveries
                            WHERE delivery_id IN (SELECT delivery_id FROM chat_deliveries
                                                   WHERE status IN ('delivered','abandoned')
                                                     AND updated_at < now() - make_interval(days => %s) LIMIT %s)""",
                        (retention_days, SWEEP_BATCH),
                    )
                    n = cur.rowcount
                deleted += n
                if n < SWEEP_BATCH:
                    break
        except Exception as err:  # noqa: BLE001 - see the docstring
            log.warning("delivery sweep skipped tenant %s: %s", r["org_key"], type(err).__name__)
    return {"deletedDeliveries": deleted}
