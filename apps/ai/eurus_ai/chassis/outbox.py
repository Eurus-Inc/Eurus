"""Transactional outbox and inbox, shared with the control plane.

publish() writes in the caller's transaction. A consumer's handler has two phases: it computes without holding a
database transaction (parsing, embedding, network calls), then returns a writer that runs inside the transaction
that also claims the event in the inbox, so each (consumer, event) is applied exactly once.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from .db import Database
from .ids import uuid7

log = logging.getLogger("eurus_ai.outbox")


@dataclass(frozen=True)
class OutboxEvent:
    id: str
    org_key: str
    type: str
    subject: str
    data: dict[str, Any]


Writer = Callable[[AsyncConnection], Awaitable[None]]
Handler = Callable[[OutboxEvent], Awaitable[Writer]]
# Called, inside the transaction that marks the event dead, so a consumer can record a final outcome.
OnDead = Callable[[OutboxEvent, AsyncConnection], Awaitable[None]]

MAX_ATTEMPTS = 5  # after this many failures an event is marked dead for the consumer and no longer retried


async def publish(conn: AsyncConnection, *, org_key: str, type: str, subject: str, data: dict[str, Any]) -> str:
    event_id = str(uuid7())
    await conn.execute(
        "INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (%s, %s, %s, %s, %s)",
        (event_id, org_key, type, subject, json.dumps(data)),
    )
    return event_id


async def _record_failure(db: Database, consumer: str, event: OutboxEvent, error: Exception) -> int:
    async with db.transaction() as conn:
        cur = await conn.execute(
            """INSERT INTO platform.outbox_failures (consumer, event_id, last_error) VALUES (%s, %s, %s)
               ON CONFLICT (consumer, event_id)
               DO UPDATE SET attempts = platform.outbox_failures.attempts + 1,
                             last_error = EXCLUDED.last_error, updated_at = now()
               RETURNING attempts""",
            (consumer, event.id, f"{type(error).__name__}: {error}"[:500]),
        )
        return (await cur.fetchone())["attempts"]


async def _dead_letter(db: Database, consumer: str, event: OutboxEvent, on_dead: OnDead | None) -> None:
    """Marks the event handled-as-failed so it stops being retried and cannot starve the events behind it."""
    async with db.transaction() as conn:
        cur = await conn.execute(
            "INSERT INTO platform.inbox (consumer, event_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (consumer, event.id),
        )
        if cur.rowcount and on_dead is not None:
            try:
                async with conn.transaction():  # a failing on_dead must not undo the dead-letter mark
                    await on_dead(event, conn)
            except Exception:
                log.exception("%s: on_dead failed for %s %s", consumer, event.type, event.id)
    log.error(
        "%s gave up on %s %s after %d attempts (see platform.outbox_failures)",
        consumer,
        event.type,
        event.id,
        MAX_ATTEMPTS,
    )


async def poll_once(
    db: Database, consumer: str, types: list[str], handler: Handler, limit: int = 50, on_dead: OnDead | None = None
) -> int:
    """One pass over pending events for this consumer. Returns how many were applied."""
    async with db.pool.connection() as conn:
        cur = await conn.execute(
            """SELECT o.id, o.org_key, o.type, o.subject, o.data FROM platform.outbox o
                WHERE o.type = ANY(%s)
                  AND NOT EXISTS (SELECT 1 FROM platform.inbox i WHERE i.consumer = %s AND i.event_id = o.id)
                ORDER BY o.created_at, o.id LIMIT %s""",
            (types, consumer, limit),
        )
        rows = await cur.fetchall()

    applied = 0
    for r in rows:
        event = OutboxEvent(str(r["id"]), r["org_key"], r["type"], r["subject"], r["data"])
        try:
            writer = await handler(event)
            async with db.transaction() as conn:
                cur = await conn.execute(
                    "INSERT INTO platform.inbox (consumer, event_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (consumer, event.id),
                )
                if cur.rowcount == 0:
                    continue  # another worker already applied it
                await writer(conn)
                applied += 1
        except Exception as exc:
            # Rolled back, so the event is retried on the next pass, up to MAX_ATTEMPTS; then it is marked dead.
            log.exception("%s failed on %s %s", consumer, event.type, event.id)
            if await _record_failure(db, consumer, event, exc) >= MAX_ATTEMPTS:
                await _dead_letter(db, consumer, event, on_dead)
    return applied
