"""Tenant tables owned by AI-plane modules. Each module registers migrations; they are applied lazily, once per
tenant per process, because the control plane creates the tenant schema but does not know these tables."""

from dataclasses import dataclass

from psycopg import AsyncConnection, sql

from .db import Database
from .tenant import TenantContext


@dataclass(frozen=True)
class Migration:
    version: int
    sql: str


_registry: dict[str, list[Migration]] = {}
_ready: set[str] = set()


def register_tenant_migrations(module: str, migrations: list[Migration]) -> None:
    _registry[module] = migrations


async def _apply(conn: AsyncConnection, schema: str) -> None:
    await conn.execute("SELECT pg_advisory_xact_lock(7340002)")
    await conn.execute(
        sql.SQL(
            "CREATE TABLE IF NOT EXISTS {}._migrations (module text NOT NULL, version int NOT NULL, "
            "applied_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (module, version))"
        ).format(sql.Identifier(schema))
    )
    await conn.execute(sql.SQL("SET LOCAL search_path TO {}, platform, public").format(sql.Identifier(schema)))
    for module, migrations in _registry.items():
        for m in sorted(migrations, key=lambda m: m.version):
            check = sql.SQL("SELECT 1 FROM {}._migrations WHERE module = %s AND version = %s")
            cur = await conn.execute(check.format(sql.Identifier(schema)), (module, m.version))
            if await cur.fetchone():
                continue
            await conn.execute(m.sql)
            await conn.execute(
                sql.SQL("INSERT INTO {}._migrations (module, version) VALUES (%s, %s)").format(sql.Identifier(schema)),
                (module, m.version),
            )


async def ensure_tenant_tables(db: Database, ctx: TenantContext) -> None:
    """Applies pending AI-plane migrations to the tenant's schema. Cheap after the first call in a process."""
    if ctx.org_key in _ready:
        return
    async with db.transaction() as conn:
        await _apply(conn, ctx.postgres_schema)
    _ready.add(ctx.org_key)


def forget_tenant(org_key: str) -> None:
    """For tests that drop and recreate schemas."""
    _ready.discard(org_key)
