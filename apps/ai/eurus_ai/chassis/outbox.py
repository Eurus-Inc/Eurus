"""The outbox: how this app publishes events and consumes them, following contracts/events/README.md exactly.

Publishing: an event is written into platform.outbox in the SAME transaction as the change it describes, so the change
and its announcement both happen or neither does.

Consuming: delivery is tracked per (consumer, event) in platform.outbox_deliveries, shared with the control plane:

    pending --handled--> applied
    pending --failed---> pending again, after a back-off (4 s, 8 s, 16 s ... capped at 300 s)
    pending --5 failures, a PermanentError or a tenant mismatch--> parked (a person looks; `unpark` retries it)

A consumer uses one of two paths, chosen when it is declared:

  SHORT path (the protocol's one-transaction path, the same as the control plane's outbox.ts): claim, handler and
  "applied" commit in ONE transaction, so the effect happens exactly once. For handlers that only write to the database
  and finish in well under a second.

  LEASE path (decision 0015, D-5d): for handlers that wait on a parser, a model or the network for seconds or minutes.
  Holding a transaction that long is impossible (our 30 s idle-in-transaction limit ends the session). Instead:
    1. claim   (short transaction): hide the delivery for 60 s with a fresh claim token. Attempts + 1 here, so an
               event that crashes the worker every time still reaches the cap.
    2. compute (NO transaction open), while a heartbeat extends the lease every 20 s.
    3. apply   (short transaction): only if we still hold the claim token, write the result and mark applied.
  A worker that lost its lease (it stalled, someone else took over) finds 0 rows and writes nothing (R14).

Before any handler runs, the chassis checks the tenant (D-5i, R11): a valid org key and a subject that starts with
"<orgKey>/", else the delivery is parked at once with `tenant_mismatch`. The handler is then given a TenantContext for
that tenant, and its transaction is already pinned to the tenant's schema.
"""

import asyncio
import contextlib
import json
import logging
import os
import socket
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from eurus_ai.chassis.db import Conn, Database
from eurus_ai.chassis.errors import scrub
from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.logging import set_request_context
from eurus_ai.chassis.tenant import TenantContext, is_valid_org_key

log = logging.getLogger("eurus_ai.outbox")

# After this many attempts a delivery is parked. The same number in both apps.
MAX_ATTEMPTS = 5
# Deliveries handled per consumer per pass of `poll` (the short path; the worker loops instead).
BATCH = 50
CRASHED_TEXT = f"crashed or timed out {MAX_ATTEMPTS} times"


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    id: str
    org_key: str
    type: str
    subject: str
    data: dict[str, Any]


class PermanentError(Exception):
    """Raise from a handler when retrying cannot help (input that will never be valid). Parks at once.

    Any other error counts as transient and is retried with back-off. The same class as the control plane's.
    """


class TenantMismatchError(PermanentError):
    """The event names a tenant it cannot act on (D-5i). Stored as "tenant_mismatch: ..." in last_error."""


class TenantUnavailableError(Exception):
    """The event's tenant cannot be served right now. The delivery waits and tries again, WITHOUT using an attempt:
    the event is not at fault, so a long outage of the tenant must never park it."""


class TenantNotActiveError(TenantUnavailableError):
    """The organisation is disabled. Its events wait until it is active again; none is applied while it is disabled."""


class TenantNotReadyError(TenantUnavailableError):
    """The tenant's AI tables are not migrated yet (a new tenant, or one whose migration failed)."""


class RunLimitExceeded(Exception):
    """A lease-path handler ran longer than its consumer's limit and was cancelled."""


# How long a delivery waits when its tenant cannot be served (disabled, or tables not ready).
DEFER_SECONDS = 60


class TenantGate(Protocol):
    """What the outbox needs from the migration runner (migrate.py): may this tenant be served now?"""

    def is_ready(self, org_key: str) -> bool: ...
    async def ensure_ready(self, org_key: str) -> bool: ...


def _being_cancelled() -> bool:
    """True when THIS task was asked to stop (shutdown), not a handler that hit someone else's cancellation."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _error_text(err: BaseException) -> str:
    name = "tenant_mismatch" if isinstance(err, TenantMismatchError) else type(err).__name__
    return scrub(f"{name}: {err}")


def assert_event_tenant(org_key: str, subject: str) -> None:
    """Raises TenantMismatchError unless the org key is valid and the subject starts with "<orgKey>/"."""
    if not is_valid_org_key(org_key):
        raise TenantMismatchError("the org key is not valid")
    if not isinstance(subject, str) or not subject.startswith(f"{org_key}/"):
        raise TenantMismatchError("the subject does not start with the org key")


async def publish(conn: Conn, *, org_key: str, type: str, subject: str, data: dict[str, Any]) -> str:
    """Writes an event in the caller's transaction (`conn` must be inside one). Returns the event id.

    The subject must start with "<orgKey>/" (D-5i): consumers park anything else, so a wrong one is refused here, where
    the bug is.
    """
    assert_event_tenant(org_key, subject)
    event_id = uuid7()
    await conn.execute(
        "INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (%s, %s, %s, %s, %s)",
        (event_id, org_key, type, subject, json.dumps(data)),
    )
    return event_id


ShortHandler = Callable[[OutboxEvent, TenantContext, Conn], Awaitable[None]]
LeaseCompute = Callable[[OutboxEvent, TenantContext, "Lease"], Awaitable[Any]]
LeaseApply = Callable[[OutboxEvent, TenantContext, Any, Conn], Awaitable[None]]


@dataclass(frozen=True)
class Consumer:
    """One consumer: a name (its rows in outbox_deliveries), the event types it reads, and how it handles them."""

    name: str
    types: tuple[str, ...]
    path: Literal["short", "lease"]
    handler: ShortHandler | None = None
    compute: LeaseCompute | None = None
    apply: LeaseApply | None = None
    # How long a claim hides the delivery (MBD ADR-153: 60 s). The heartbeat renews it every third of that.
    lease_seconds: int = 60
    # Hard limit per handler run; then it is cancelled and counted as a failure (MBD: events up to 10 minutes).
    max_run_seconds: int = 600
    # Handlers this consumer runs at once in one worker process.
    concurrency: int = 1
    # How often an idle consumer looks for new work.
    poll_ms: int = 1_000

    def __post_init__(self) -> None:
        problems = []
        if not self.name or not self.types:
            problems.append("a consumer needs a name and at least one event type")
        if self.path == "short" and self.handler is None:
            problems.append("a short-path consumer needs `handler`")
        if self.path == "lease" and (self.compute is None or self.apply is None):
            problems.append("a lease-path consumer needs `compute` and `apply`")
        for value, low, high, what in (
            (self.lease_seconds, 15, 600, "lease_seconds"),
            (self.max_run_seconds, 1, 3_600, "max_run_seconds"),
            (self.concurrency, 1, 32, "concurrency"),
            (self.poll_ms, 100, 60_000, "poll_ms"),
        ):
            if not low <= value <= high:
                problems.append(f"{what} must be from {low} to {high}")
        if problems:
            raise ValueError(f"consumer {self.name!r}: " + "; ".join(problems))

    @classmethod
    def short(cls, name: str, types: list[str], handler: ShortHandler, **options: Any) -> "Consumer":
        return cls(name=name, types=tuple(types), path="short", handler=handler, **options)

    @classmethod
    def lease(cls, name: str, types: list[str], compute: LeaseCompute, apply: LeaseApply, **options: Any) -> "Consumer":
        return cls(name=name, types=tuple(types), path="lease", compute=compute, apply=apply, **options)

    @property
    def heartbeat_seconds(self) -> float:
        # Two missed heartbeats still leave the lease alive.
        return self.lease_seconds / 3


@dataclass
class Claim:
    """A lease-path delivery this worker holds. Every later write is conditional on `token` (R14)."""

    event: OutboxEvent
    attempts: int
    token: str
    worker: str


@dataclass
class Lease:
    """What a lease-path `compute` sees: it can check whether it still holds the lease and stop early if not."""

    claim: Claim
    lost: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def is_lost(self) -> bool:
        return self.lost.is_set()


Outcome = Literal["none", "applied", "failed", "parked", "lost", "deferred"]


def default_worker_id() -> str:
    """'ai-worker@host:pid': who holds a lease, shown in claimed_by for diagnosis."""
    return f"ai-worker@{socket.gethostname()}:{os.getpid()}"


class Outbox:
    def __init__(self, db: Database, worker_id: str | None = None, gate: TenantGate | None = None) -> None:
        self._db = db
        self._gate = gate
        self.worker_id = worker_id or default_worker_id()
        self._registered: set[str] = set()
        # org_key -> (org_id, status, monotonic expiry): the event's tenant, looked up once per 10 s.
        self._orgs: dict[str, tuple[str, str, float]] = {}

    # ------------------------------------------------------------------------------------------ protocol steps 1-2

    async def register(self, c: Consumer) -> None:
        """Step 1: tell retention this consumer exists and which types it reads (once per process)."""
        if c.name in self._registered:
            return
        await self._db.platform_query(
            """INSERT INTO platform.outbox_consumers (name, types) VALUES (%s, %s)
               ON CONFLICT (name) DO UPDATE SET types = EXCLUDED.types, updated_at = now()""",
            (c.name, list(c.types)),
        )
        self._registered.add(c.name)

    async def enrol(self, c: Consumer) -> None:
        """Step 2: one pending delivery row for every event of our types we have not seen yet."""
        await self._db.platform_query(
            """INSERT INTO platform.outbox_deliveries (consumer, event_id, available_at)
               SELECT %s, o.id, o.created_at FROM platform.outbox o
                WHERE o.type = ANY(%s)
                  AND NOT EXISTS (SELECT 1 FROM platform.outbox_deliveries d
                                   WHERE d.consumer = %s AND d.event_id = o.id)
               ON CONFLICT DO NOTHING""",
            (c.name, list(c.types), c.name),
        )

    async def poll(self, c: Consumer) -> int:
        """One pass for one consumer: register, enrol, then handle up to BATCH deliveries. Returns how many applied.

        Used by tests and by simple callers; the worker runs `run_once` in its own loop instead.
        """
        await self.register(c)
        await self.enrol(c)
        applied = 0
        for _ in range(BATCH):
            outcome = await self.run_once(c)
            if outcome == "none":
                break
            if outcome == "applied":
                applied += 1
        return applied

    async def run_once(self, c: Consumer) -> Outcome:
        return await (self.run_short(c) if c.path == "short" else self.run_lease(c))

    # ------------------------------------------------------------------------------------------ the tenant

    async def _tenant(self, event: OutboxEvent, job: str, conn: Conn | None = None) -> TenantContext:
        """The event's tenant, checked (R11). It must exist (else parked), be active and have its AI tables migrated
        (else the delivery waits without using an attempt).

        With `conn` (the delivery's own transaction) the organisation is read fresh, inside that transaction, right
        before the effect is written. Without it (the lease path, before computing) a 10 s cache is used and a tenant
        created after start-up is migrated here on first use (D-5f).
        """
        assert_event_tenant(event.org_key, event.subject)
        q = "SELECT org_id::text AS org_id, status FROM platform.orgs WHERE org_key = %s"
        if conn is not None:
            rows = await (await conn.execute(q, (event.org_key,))).fetchall()
            found = (rows[0]["org_id"], rows[0]["status"]) if rows else None
        else:
            cached = self._orgs.get(event.org_key)
            if cached is None or cached[2] <= time.monotonic():
                rows = await self._db.platform_query(q, (event.org_key,))
                cached = (rows[0]["org_id"], rows[0]["status"], time.monotonic() + 10) if rows else None
                if cached is not None:
                    self._orgs[event.org_key] = cached
            found = cached[:2] if cached else None
        if found is None:
            raise TenantMismatchError("the organisation does not exist")
        if found[1] != "active":
            raise TenantNotActiveError("the organisation is not active; the event waits")
        if self._gate is not None:
            # Inside a transaction only the quick in-memory check: migrating needs a second connection, which the
            # caller does after its transaction has ended (run_short).
            ready = (
                self._gate.is_ready(event.org_key) if conn is not None else await self._gate.ensure_ready(event.org_key)
            )
            if not ready:
                raise TenantNotReadyError("the tenant's AI tables are not ready; the event waits")
        return TenantContext.for_job(event.org_key, found[0], job)

    async def _defer(
        self,
        c: Consumer,
        event_id: str,
        err: TenantUnavailableError,
        *,
        attempts_seen: int | None = None,
        token: str | None = None,
        delay_s: int = DEFER_SECONDS,
    ) -> None:
        """The tenant cannot be served now: try again later, and give back the attempt (the event is not at fault)."""
        if token is not None:
            # Lease path: the claim counted an attempt; give it back and release the claim.
            await self._db.platform_query(
                """UPDATE platform.outbox_deliveries
                      SET attempts = GREATEST(attempts - 1, 0), claim_token = NULL, last_error = %s,
                          available_at = now() + make_interval(secs => %s)
                    WHERE consumer = %s AND event_id = %s AND claim_token = %s AND state = 'pending'""",
                (_error_text(err), delay_s, c.name, event_id, token),
            )
        else:
            await self._db.platform_query(
                """UPDATE platform.outbox_deliveries
                      SET last_error = %s, available_at = now() + make_interval(secs => %s)
                    WHERE consumer = %s AND event_id = %s AND state = 'pending' AND attempts = %s""",
                (_error_text(err), delay_s, c.name, event_id, attempts_seen),
            )
        log.info(
            "%s: event %s waits: %s",
            c.name,
            event_id,
            err,
            extra={"fields": {"consumer": c.name, "event_id": event_id}},
        )

    async def _tenant_ready_after_tx(self, org_key: str) -> bool:
        """Migrates a tenant on first use, outside any transaction. False if it cannot be served yet."""
        return self._gate is None or await self._gate.ensure_ready(org_key)

    # ------------------------------------------------------------------------------------------ the short path

    async def run_short(self, c: Consumer) -> Outcome:
        """Claims, handles and settles one delivery in ONE transaction (the protocol's step 3)."""
        claimed: tuple[OutboxEvent, int] | None = None
        try:
            async with self._db.platform_tx() as conn:
                cur = await conn.execute(
                    """SELECT d.event_id::text AS event_id, d.attempts, o.org_key, o.type, o.subject, o.data
                         FROM platform.outbox_deliveries d JOIN platform.outbox o ON o.id = d.event_id
                        WHERE d.consumer = %s AND d.state = 'pending' AND d.available_at <= now()
                        ORDER BY d.available_at, d.event_id
                        LIMIT 1
                        FOR UPDATE OF d SKIP LOCKED""",
                    (c.name,),
                )
                row = await cur.fetchone()
                if row is None:
                    return "none"
                event = _event(row)
                claimed = (event, row["attempts"])
                set_request_context(tenant=event.org_key if is_valid_org_key(event.org_key) else "_invalid")
                ctx = await self._tenant(event, c.name, conn)
                # From here the transaction sees the tenant's tables; platform tables are always schema-qualified.
                await Database.pin_tenant(conn, ctx)
                await c.handler(event, ctx, conn)  # type: ignore[misc]
                await conn.execute(
                    """UPDATE platform.outbox_deliveries
                          SET state = 'applied', applied_at = now(), last_error = NULL
                        WHERE consumer = %s AND event_id = %s""",
                    (c.name, event.id),
                )
            return "applied"
        except (Exception, asyncio.CancelledError) as err:
            if claimed is None or (isinstance(err, asyncio.CancelledError) and _being_cancelled()):
                raise  # the claim itself failed (database down), or we are shutting down: nothing to record
            # The transaction rolled back: the handler's writes are gone and the delivery is still pending.
            event, attempts = claimed
            if isinstance(err, TenantUnavailableError):
                ready = isinstance(err, TenantNotReadyError) and await self._tenant_ready_after_tx(event.org_key)
                await self._defer(c, event.id, err, attempts_seen=attempts, delay_s=0 if ready else DEFER_SECONDS)
                return "deferred"
            log.warning(
                "%s failed on %s %s: %s",
                c.name,
                event.type,
                event.id,
                _error_text(err),
                extra={"fields": {"consumer": c.name, "event_id": event.id}},
            )
            await self._record_short_failure(c, event.id, attempts, err)
            return "failed"

    async def _record_short_failure(self, c: Consumer, event_id: str, attempts_seen: int, err: BaseException) -> None:
        """The protocol's step 4: a compare-and-set on `attempts`, so the same failure is never counted twice."""
        rows = await self._db.platform_query(
            """UPDATE platform.outbox_deliveries
                  SET attempts = attempts + 1,
                      last_error = %s,
                      available_at = now() + make_interval(secs => LEAST(300, 4 * power(2, LEAST(attempts, 8)))),
                      state = CASE WHEN %s OR attempts + 1 >= %s THEN 'parked' ELSE 'pending' END
                WHERE consumer = %s AND event_id = %s AND state = 'pending' AND attempts = %s
                RETURNING state, attempts""",
            (
                _error_text(err),
                isinstance(err, PermanentError),
                MAX_ATTEMPTS,
                c.name,
                event_id,
                attempts_seen,
            ),
        )
        if rows and rows[0]["state"] == "parked":
            log.error("%s parked event %s after %s attempt(s)", c.name, event_id, rows[0]["attempts"])

    # ------------------------------------------------------------------------------------------ the lease path

    async def claim(self, c: Consumer, worker: str | None = None) -> Claim | Literal["parked"] | None:
        """Lease step 1. Returns the claim, None if nothing is due, or "parked" if the claim hit the crash cap."""
        token = str(uuid.uuid4())
        holder = worker or self.worker_id
        rows = await self._db.platform_query(
            """WITH c AS (
                 UPDATE platform.outbox_deliveries d
                    SET available_at = now() + make_interval(secs => %s),
                        claim_token = %s, claimed_by = %s, claimed_at = now(), attempts = d.attempts + 1
                  WHERE (d.consumer, d.event_id) = (
                          SELECT consumer, event_id FROM platform.outbox_deliveries
                           WHERE consumer = %s AND state = 'pending' AND available_at <= now()
                           ORDER BY available_at, event_id LIMIT 1
                           FOR UPDATE SKIP LOCKED)
                 RETURNING d.event_id, d.attempts)
               SELECT c.event_id::text AS event_id, c.attempts, o.org_key, o.type, o.subject, o.data
                 FROM c JOIN platform.outbox o ON o.id = c.event_id""",
            (c.lease_seconds, token, holder, c.name),
        )
        if not rows:
            return None
        row = rows[0]
        claim = Claim(event=_event(row), attempts=row["attempts"], token=token, worker=holder)
        if claim.attempts > MAX_ATTEMPTS:
            # The claims before this one never settled: each crashed or hung the worker. Do not run it again.
            await self._db.platform_query(
                """UPDATE platform.outbox_deliveries SET state = 'parked', last_error = %s, claim_token = NULL
                    WHERE consumer = %s AND event_id = %s AND claim_token = %s""",
                (CRASHED_TEXT, c.name, claim.event.id, token),
            )
            log.error("%s parked event %s: %s", c.name, claim.event.id, CRASHED_TEXT)
            return "parked"
        return claim

    async def heartbeat(self, c: Consumer, claim: Claim) -> bool:
        """Lease step 3. False means the lease is lost (expired and re-claimed, or parked): stop the work."""
        rows = await self._db.platform_query(
            """UPDATE platform.outbox_deliveries SET available_at = now() + make_interval(secs => %s)
                WHERE consumer = %s AND event_id = %s AND claim_token = %s AND state = 'pending'
                RETURNING 1 AS ok""",
            (c.lease_seconds, c.name, claim.event.id, claim.token),
        )
        return bool(rows)

    async def apply(
        self, c: Consumer, claim: Claim, ctx: TenantContext | None, write: Callable[[Conn], Awaitable[None]]
    ) -> bool:
        """Lease step 4: writes the result only if this worker still holds the lease. False: nothing was written."""
        async with self._db.platform_tx() as conn:
            cur = await conn.execute(
                """SELECT 1 FROM platform.outbox_deliveries
                    WHERE consumer = %s AND event_id = %s AND claim_token = %s AND state = 'pending'
                    FOR UPDATE""",
                (c.name, claim.event.id, claim.token),
            )
            if await cur.fetchone() is None:
                return False
            if ctx is not None:
                # Read the organisation again, inside this transaction: it may have been disabled while computing.
                # (Raises TenantNotActiveError, which rolls back and makes the event wait.)
                await self._tenant(claim.event, ctx.user_id.removeprefix("system:"), conn)
                await Database.pin_tenant(conn, ctx)
            await write(conn)
            await conn.execute(
                """UPDATE platform.outbox_deliveries
                      SET state = 'applied', applied_at = now(), last_error = NULL, claim_token = NULL
                    WHERE consumer = %s AND event_id = %s AND claim_token = %s""",
                (c.name, claim.event.id, claim.token),
            )
        return True

    async def fail(self, c: Consumer, claim: Claim, err: BaseException) -> str | None:
        """Lease step 5. The attempt was counted at claim. Returns the new state, or None if we no longer hold it."""
        rows = await self._db.platform_query(
            """UPDATE platform.outbox_deliveries
                  SET last_error = %s, claim_token = NULL,
                      available_at = now() + make_interval(secs => LEAST(300, 4 * power(2, LEAST(attempts - 1, 8)))),
                      state = CASE WHEN %s OR attempts >= %s THEN 'parked' ELSE 'pending' END
                WHERE consumer = %s AND event_id = %s AND claim_token = %s AND state = 'pending'
                RETURNING state, attempts""",
            (
                _error_text(err),
                isinstance(err, PermanentError),
                MAX_ATTEMPTS,
                c.name,
                claim.event.id,
                claim.token,
            ),
        )
        if not rows:
            return None
        if rows[0]["state"] == "parked":
            log.error("%s parked event %s after %s attempt(s)", c.name, claim.event.id, rows[0]["attempts"])
        return rows[0]["state"]

    async def run_lease(self, c: Consumer, worker: str | None = None) -> Outcome:
        """Claims one delivery and runs it through the whole lease path."""
        claim = await self.claim(c, worker)
        if claim is None:
            return "none"
        if claim == "parked":
            return "parked"
        event = claim.event
        set_request_context(tenant=event.org_key if is_valid_org_key(event.org_key) else "_invalid")
        try:
            ctx = await self._tenant(event, c.name)
        except TenantUnavailableError as err:
            await self._defer(c, event.id, err, token=claim.token)
            return "deferred"
        except Exception as err:  # noqa: BLE001 - recorded as the delivery's failure
            state = await self.fail(c, claim, err)
            return "parked" if state == "parked" else "failed"

        lease = Lease(claim)
        compute = asyncio.ensure_future(c.compute(event, ctx, lease))  # type: ignore[misc]
        beat = asyncio.ensure_future(self._heartbeats(c, lease))
        lost = asyncio.ensure_future(lease.lost.wait())
        try:
            done, _ = await asyncio.wait(
                {compute, lost}, timeout=c.max_run_seconds, return_when=asyncio.FIRST_COMPLETED
            )
            if compute not in done:
                compute.cancel()
                await asyncio.gather(compute, return_exceptions=True)
                if lease.is_lost:
                    log.warning("%s lost the lease on %s; its work is discarded", c.name, event.id)
                    return "lost"
                await self.fail(c, claim, RunLimitExceeded(f"the handler ran longer than {c.max_run_seconds} s"))
                return "failed"
            try:
                result = compute.result()
                ok = await self.apply(c, claim, ctx, lambda conn: c.apply(event, ctx, result, conn))  # type: ignore[misc]
            except TenantUnavailableError as err:
                await self._defer(c, event.id, err, token=claim.token)
                return "deferred"
            except (Exception, asyncio.CancelledError) as err:
                if isinstance(err, asyncio.CancelledError) and _being_cancelled():
                    raise
                # A handler error, or a handler that hit someone else's cancellation: an ordinary failure.
                log.warning("%s failed on %s %s: %s", c.name, event.type, event.id, _error_text(err))
                state = await self.fail(c, claim, err if isinstance(err, Exception) else RuntimeError("cancelled"))
                return "parked" if state == "parked" else "failed"
            if not ok:
                log.warning("%s lost the lease on %s before applying; its result is discarded", c.name, event.id)
                return "lost"
            return "applied"
        except asyncio.CancelledError:
            # Shutdown: hand the delivery back at once, without using an attempt. Stopping a worker is not the event's
            # fault, so rolling deploys during long runs must never park it.
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._release(c, claim), 2)
            raise
        finally:
            for t in (beat, lost, compute):
                t.cancel()
            await asyncio.gather(beat, lost, compute, return_exceptions=True)

    async def _release(self, c: Consumer, claim: Claim) -> None:
        await self._db.platform_query(
            """UPDATE platform.outbox_deliveries
                  SET attempts = GREATEST(attempts - 1, 0), claim_token = NULL, available_at = now()
                WHERE consumer = %s AND event_id = %s AND claim_token = %s AND state = 'pending'""",
            (c.name, claim.event.id, claim.token),
        )

    async def _heartbeats(self, c: Consumer, lease: Lease) -> None:
        while True:
            await asyncio.sleep(c.heartbeat_seconds)
            try:
                if not await self.heartbeat(c, lease.claim):
                    lease.lost.set()
                    return
            except Exception as err:  # noqa: BLE001 - a database blip: try again next tick; two misses still fit
                log.warning("heartbeat for %s %s failed: %s", c.name, lease.claim.event.id, type(err).__name__)

    # ------------------------------------------------------------------------------------------ operators

    async def backlog(self, consumers: list[str]) -> list[dict[str, Any]]:
        """Pending and parked counts per consumer, and the age of the oldest pending delivery."""
        if not consumers:
            return []
        rows = await self._db.platform_query(
            """SELECT consumer,
                      count(*) FILTER (WHERE state = 'pending')::int AS pending,
                      count(*) FILTER (WHERE state = 'parked')::int AS parked,
                      COALESCE(EXTRACT(EPOCH FROM now() - min(created_at) FILTER (WHERE state = 'pending')), 0)::float
                        AS oldest
                 FROM platform.outbox_deliveries WHERE state IN ('pending', 'parked') AND consumer = ANY(%s)
                GROUP BY consumer ORDER BY consumer""",
            (consumers,),
        )
        return [
            {
                "consumer": r["consumer"],
                "pending": r["pending"],
                "parked": r["parked"],
                "oldestPendingSeconds": round(r["oldest"]),
            }
            for r in rows
        ]


def _event(row: dict[str, Any]) -> OutboxEvent:
    data = row["data"]
    return OutboxEvent(
        id=row["event_id"],
        org_key=row["org_key"],
        type=row["type"],
        subject=row["subject"],
        data=data if isinstance(data, dict) else {},
    )
