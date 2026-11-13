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


async def publish(conn: AsyncConnection, *, org_key: str, type: str, subject: str, data: dict[str, Any]) -> str:
    event_id = str(uuid7())
    await conn.execute(
        "INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (%s, %s, %s, %s, %s)",
        (event_id, org_key, type, subject, json.dumps(data)),
    )
    return event_id


async def poll_once(db: Database, consumer: str, types: list[str], handler: Handler, limit: int = 50) -> int:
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
        except Exception:
            # Rolled back, so the event is retried on the next pass.
            log.exception("%s failed on %s %s", consumer, event.type, event.id)
    return applied
