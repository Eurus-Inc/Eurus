from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg import AsyncConnection, sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .platform_sql import PLATFORM_SQL
from .tenant import TenantContext


class Database:
    """Connection pool. Tenant work runs in a transaction whose search_path is the tenant's schema only."""

    def __init__(self, url: str, max_size: int = 10) -> None:
        self.pool = AsyncConnectionPool(
            url, min_size=1, max_size=max_size, open=False, kwargs={"row_factory": dict_row}
        )

    async def open(self) -> None:
        await self.pool.open(wait=True, timeout=15)
        async with self.transaction() as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(7340001)")
            await conn.execute(PLATFORM_SQL)

    async def close(self) -> None:
        await self.pool.close()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        async with self.pool.connection() as conn, conn.transaction():
            yield conn

    @asynccontextmanager
    async def tenant_tx(self, ctx: TenantContext) -> AsyncIterator[AsyncConnection]:
        async with self.transaction() as conn:
            await conn.execute(
                sql.SQL("SET LOCAL search_path TO {}, platform, public").format(sql.Identifier(ctx.postgres_schema))
            )
            yield conn


_db: Database | None = None


def set_db(db: Database | None) -> None:
    global _db
    _db = db


def get_db() -> Database:
    if _db is None:
        raise RuntimeError("database is not initialised")
    return _db
