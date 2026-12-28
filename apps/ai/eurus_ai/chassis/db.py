"""Database access for the AI plane: two connection pools and the only ways to use them.

Every customer ("tenant") has its own PostgreSQL schema t_<orgKey>, created by the control plane. This file is where
work is pinned to one of them, so ``SELECT * FROM chunks`` can only ever see the chunks of the tenant it runs for.

Two pools (decision 0015, D-5l; rule R12):
  - the REQUEST pool runs every transaction. It never keeps state on a connection between transactions (only
    ``SET LOCAL``, no prepared statements), so a transaction pooler such as PgBouncer can be put in front of it later
    without code changes;
  - the SESSION pool (2 connections) is for the few things that need one connection for a long time: session advisory
    locks (single-replica jobs) and ``LISTEN`` (step 9's Stop signal). It must always reach PostgreSQL directly
    (EURUS_PLATFORM_PG_SESSION_DSN).

Ways in:
  tenant_tx(ctx)          a transaction pinned to one tenant's schema. The only way to reach tenant tables.
  platform_tx()           a transaction on platform tables (outbox, deliveries), not tied to a tenant.
  platform_query(sql, p)  one statement on platform tables, outside a transaction.
  with_session_lock(key)  "am I the one replica that runs this job?"
  listen(channel)         notifications sent with NOTIFY.
"""

import asyncio
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from eurus_ai.chassis.settings import Settings
from eurus_ai.chassis.tenant import TenantContext, is_valid_org_key

Conn = AsyncConnection[dict[str, Any]]

_CHANNEL = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def _pin_statements(org_key: str) -> list[sql.Composed]:
    # A schema name cannot be a query parameter, so it is written into the SQL text. That is only safe because the key
    # was checked to be 3-32 lowercase letters or digits; sql.Identifier quotes it on top.
    if not is_valid_org_key(org_key):
        raise ValueError("invalid tenant")
    return [
        # SET LOCAL lasts only until the transaction ends, so the setting can never leak to the next piece of work that
        # reuses this connection, possibly for another tenant (R2). `platform` and `public` stay visible.
        sql.SQL("SET LOCAL search_path TO {}, platform, public").format(sql.Identifier(f"t_{org_key}")),
        # The tenant for row-level security policies on shared tables (MBD §5.9.1), ready for when they exist.
        sql.SQL("SELECT set_config('app.tenant', {}, true)").format(sql.Literal(org_key)),
    ]


class Database:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        db = settings.db
        name = f"eurus-ai-{settings.role}"

        async def configure(conn: Conn) -> None:
            # Server-side limits for every new connection (D-1k, D-5m). They are SET on the session rather than sent as
            # start-up options, because poolers drop those. (Behind a pooler they would move to ALTER ROLE ... SET.)
            #   - statement_timeout: a runaway statement is cancelled;
            #   - lock_timeout: a statement never waits more than 3 s behind someone else's lock (the caller gets 503);
            #   - idle_in_transaction_session_timeout: a transaction left open by a bug is ended.
            await conn.execute(
                "SELECT set_config('statement_timeout', %s, false), set_config('lock_timeout', %s, false),"
                " set_config('idle_in_transaction_session_timeout', %s, false)",
                (
                    f"{db.statement_timeout_ms}ms",
                    f"{db.lock_timeout_ms}ms",
                    f"{db.idle_in_transaction_timeout_ms}ms",
                ),
            )

        common = dict(
            open=False,
            # Hand out a connection only after checking it still works: after a database restart, dead connections are
            # replaced instead of failing the next request.
            check=AsyncConnectionPool.check_connection,
            # Reconnect every 30 minutes: spreads reconnects over time and picks up a database fail-over.
            max_lifetime=30 * 60,
            # Waiting for a free connection is bounded too; then the caller gets 503, never an endless wait (R6).
            timeout=db.pool_timeout_ms / 1000,
            configure=configure,
        )
        kwargs = dict(
            # Every statement commits on its own unless it runs inside `conn.transaction()`; nothing is left open.
            autocommit=True,
            row_factory=dict_row,
            connect_timeout=max(2, db.connect_timeout_ms // 1000),
            application_name=name,
            # No automatic server-side prepared statements: they belong to one server connection and break behind a
            # transaction pooler (D-5l). The cost is a few microseconds of parsing per statement.
            prepare_threshold=None,
        )
        self.request_pool: AsyncConnectionPool = AsyncConnectionPool(
            settings.postgres_url,
            min_size=min(2, db.pool_max),
            max_size=db.pool_max,
            kwargs=kwargs,
            name=f"{name}-request",
            **common,
        )
        self.session_pool: AsyncConnectionPool = AsyncConnectionPool(
            settings.session_dsn,
            min_size=1,
            max_size=db.session_pool_max,
            kwargs={**kwargs, "application_name": f"{name}-session"},
            name=f"{name}-session",
            **common,
        )
        self._opened = False

    async def open(self) -> None:
        """Starts the pools. Does not wait for the database: if it is down, the app stays up but not ready."""
        if self._opened:
            return
        self._opened = True
        await self.request_pool.open(wait=False)
        await self.session_pool.open(wait=False)

    async def close(self) -> None:
        """Closes both pools once. Called LAST at shutdown, after requests and handlers have finished."""
        if not self._opened:
            return
        self._opened = False
        await asyncio.gather(self.request_pool.close(), self.session_pool.close(), return_exceptions=True)

    # ------------------------------------------------------------------------------------------- transactions

    @asynccontextmanager
    async def tenant_tx(self, ctx: TenantContext, *, timeout_s: float | None = None) -> AsyncIterator[Conn]:
        """A transaction pinned to the tenant's schema. Commits when the block ends; rolls back if it raises.

        `timeout_s` bounds the wait for a free pooled connection for this one call (default: the pool's own timeout).
        A caller with a deadline (retrieval, step 8) passes the time it has left, so a busy pool cannot outlast it.
        """
        statements = _pin_statements(ctx.org_key)
        async with self.request_pool.connection(timeout=timeout_s) as conn, conn.transaction():
            for s in statements:
                await conn.execute(s)
            yield conn

    @asynccontextmanager
    async def platform_tx(self) -> AsyncIterator[Conn]:
        """A transaction that is not tied to a tenant. For platform tables only (always schema-qualified)."""
        async with self.request_pool.connection() as conn, conn.transaction():
            yield conn

    async def platform_query(self, query: Any, params: Sequence[Any] | None = None) -> list[dict[str, Any]]:
        """One statement on PLATFORM tables, outside any transaction. Returns the rows (empty when it returns none)."""
        async with self.request_pool.connection() as conn:
            cur = await conn.execute(query, params)
            return await cur.fetchall() if cur.description else []

    async def execute_outside_transaction(self, query: Any, *, statement_timeout_ms: int | None = None) -> None:
        """Runs ONE statement that PostgreSQL refuses inside a transaction (CREATE INDEX CONCURRENTLY, step 7).

        The statement must name its tables with their schema: no tenant is pinned here, because pinning needs a
        transaction. Only our own code builds such statements, from validated names.

        `statement_timeout_ms` replaces this connection's limit for that one statement (0 = none: an index build on a
        large table may take minutes) and puts the previous value back afterwards, so the pooled connection keeps its
        own limit for the next user.
        """
        async with self.request_pool.connection() as conn:
            if statement_timeout_ms is None:
                await conn.execute(query)
                return
            row = await (await conn.execute("SELECT current_setting('statement_timeout') AS t")).fetchone()
            previous = row["t"] if row else "0"
            await conn.execute("SELECT set_config('statement_timeout', %s, false)", (f"{statement_timeout_ms}ms",))
            try:
                await conn.execute(query)
            finally:
                await conn.execute("SELECT set_config('statement_timeout', %s, false)", (previous,))

    @staticmethod
    async def pin_tenant(conn: Conn, ctx: TenantContext) -> None:
        """Pins an open transaction (for example an outbox delivery's) to a tenant, for the rest of that transaction."""
        for s in _pin_statements(ctx.org_key):
            await conn.execute(s)

    # ------------------------------------------------------------------------------------------- session pool

    @asynccontextmanager
    async def with_session_lock(self, key: int) -> AsyncIterator[bool]:
        """Yields True if this process got the job lock `key`, False if another process holds it.

        A SESSION advisory lock on a connection outside any transaction, so the idle-in-transaction limit cannot cut it
        off while the job works on other connections. If the process dies, PostgreSQL releases it with the connection.
        On the session pool, because a transaction pooler would lose it (R12).
        """
        async with self.session_pool.connection() as conn:
            row = await (await conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (key,))).fetchone()
            locked = bool(row and row["ok"])
            try:
                yield locked
            finally:
                if locked:
                    try:
                        await conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
                    except Exception:  # noqa: BLE001 - the connection is gone, and the lock with it
                        pass

    async def listen(self, channel: str) -> AsyncIterator[str]:
        """Yields the payload of every NOTIFY on `channel` until the caller stops iterating.

        Holds one session-pool connection for as long as it runs (step 9 listens for the Stop signal from step 4). A
        missed notification is not lost for good: step 4's heartbeat reply repeats the cancel, so this is only the fast
        path.
        """
        if not _CHANNEL.fullmatch(channel):
            raise ValueError("invalid channel name")
        async with self.session_pool.connection() as conn:
            await conn.execute(sql.SQL("LISTEN {}").format(sql.Identifier(channel)))
            try:
                async for note in conn.notifies():
                    yield note.payload
            finally:
                try:
                    await conn.execute(sql.SQL("UNLISTEN {}").format(sql.Identifier(channel)))
                except Exception:  # noqa: BLE001 - a broken connection is discarded by the pool anyway
                    pass

    async def ping(self, timeout_s: float = 1.0) -> None:
        """'Is the database answering?' for readiness. Raises when it is not, within `timeout_s`.

        On the request pool, the one requests use: if every connection there stays busy for a second, this instance
        cannot serve and should get no traffic. (LISTEN and job locks may rightly hold the whole session pool.)
        """
        async with asyncio.timeout(timeout_s), self.request_pool.connection(timeout=timeout_s) as conn:
            await conn.execute("SELECT 1")

    def stats(self) -> dict[str, dict[str, int]]:
        """Pool usage for the readiness details: connections open, idle, and callers waiting for one."""

        def one(pool: AsyncConnectionPool) -> dict[str, int]:
            s = pool.get_stats()
            return {
                "size": s.get("pool_size", 0),
                "idle": s.get("pool_available", 0),
                "waiting": s.get("requests_waiting", 0),
                "max": pool.max_size,
            }

        return {"request": one(self.request_pool), "session": one(self.session_pool)}
