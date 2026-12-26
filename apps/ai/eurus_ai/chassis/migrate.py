"""The AI plane's tables inside each tenant's schema (decision 0015, D-5f).

The control plane creates a tenant (its row in platform.orgs and its schema t_<orgKey>). The AI plane does not create
tenants, but its modules (ingestion from step 7, and others) need their own tables in each tenant's schema. Each module
registers its migrations here; this file runs them, with the control plane's safety nets (chassis/ migrate.ts, decisions
D-1j and D-1l):
  - a module registers once, with unique, positive whole-number versions;
  - each applied script's checksum is stored; an applied script that was later edited refuses that tenant;
  - a tenant at a version the code does not know (the database is newer than the code) refuses that tenant;
  - one lock per tenant, THE SAME lock the control plane takes, so the two apps never change one schema at once;
  - a tenant that fails is recorded and skipped; the others still start. Its requests get 503 and its deliveries back
    off until it is fixed.
  - every script must pass the migration lint (no UPDATE/DELETE, no drops, no type changes, no index on an existing
    table), because it runs while the previous release may still be serving.

The AI plane keeps its own record table, ``_ai_migrations``, so the two apps' runners never touch each other's records
(R7).

When it runs: the `migrate` role before each release, start-up of api and worker, and the first request or event for a
tenant created after start-up (``ensure_ready``).
"""

import asyncio
import hashlib
import logging
import re
import time
from dataclasses import dataclass

from psycopg import sql

from eurus_ai.chassis.db import Conn, Database
from eurus_ai.chassis.errors import scrub
from eurus_ai.chassis.tenant import is_valid_org_key

log = logging.getLogger("eurus_ai.migrate")

# The control plane's per-tenant lock space (chassis/migrate.ts TENANT_LOCK_SPACE). Shared on purpose.
TENANT_LOCK_SPACE = 7340002
# A tenant that failed on first use is tried again after this long (it may have been a database blip).
RETRY_FAILED_AFTER_S = 60


@dataclass(frozen=True, slots=True)
class Migration:
    """One script. A higher version runs after a lower one, within its module."""

    version: int
    sql: str


_registry: dict[str, tuple[Migration, ...]] = {}


def _checked(module: str, migrations: list[Migration]) -> tuple[Migration, ...]:
    seen: set[int] = set()
    for m in migrations:
        if not isinstance(m.version, int) or m.version < 1:
            raise ValueError(f'migrations of "{module}": version {m.version} must be a whole number of 1 or more')
        if m.version in seen:
            raise ValueError(f'migrations of "{module}": version {m.version} appears twice')
        seen.add(m.version)
        problems = lint_migration(m.sql)
        if problems:
            raise ValueError(f'migration "{module}" v{m.version} fails the lint: {"; ".join(problems)}')
    return tuple(sorted(migrations, key=lambda m: m.version))


def register_tenant_migrations(module: str, migrations: list[Migration]) -> None:
    """Called once by a module: "these are my tenant tables". A second call is a mistake, so it raises."""
    if module in _registry:
        raise ValueError(f'tenant migrations for "{module}" are already registered')
    _registry[module] = _checked(module, migrations)


def replace_tenant_migrations_for_tests(module: str, migrations: list[Migration]) -> None:
    """FOR TESTS ONLY: replaces (or, with an empty list, removes) a module's migrations, to simulate a release."""
    if migrations:
        _registry[module] = _checked(module, migrations)
    else:
        _registry.pop(module, None)


def registered_tenant_migrations() -> dict[str, tuple[Migration, ...]]:
    return dict(_registry)


def checksum_of(script: str) -> str:
    """SHA-256 of a script's exact text. Any edit to an applied script, even a space, changes it."""
    return hashlib.sha256(script.encode()).hexdigest()


class Migrator:
    def __init__(self, db: Database) -> None:
        self._db = db
        # org_key -> (reason, monotonic time of the failure). Shown only in the authenticated readiness details.
        self._failed: dict[str, tuple[str, float]] = {}
        # Tenants known to be up to date in this process, so a request does not re-check every time.
        self._ready: set[str] = set()
        self._locks: dict[str, asyncio.Lock] = {}

    async def ensure_tenant(self, conn: Conn, org_key: str) -> None:
        """Brings one tenant's AI tables up to date. Call it in a transaction: a failure leaves nothing half-built."""
        if not is_valid_org_key(org_key):
            raise ValueError("invalid tenant")
        schema = sql.Identifier(f"t_{org_key}")
        # Migrations may run longer than a request's limits, and may wait for the other app's migration (D-5m).
        await conn.execute("SET LOCAL statement_timeout = 0")
        await conn.execute("SET LOCAL lock_timeout = '30s'")
        await conn.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (TENANT_LOCK_SPACE, org_key))
        # The control plane creates the schema with the tenant. If it is missing, something is wrong: do not guess.
        found = await (
            await conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (f"t_{org_key}",))
        ).fetchone()
        if found is None:
            raise RuntimeError(f"tenant {org_key}: its schema does not exist (the control plane creates it)")
        await conn.execute(
            sql.SQL(
                """CREATE TABLE IF NOT EXISTS {}._ai_migrations (
                     module text NOT NULL, version int NOT NULL, checksum text NOT NULL,
                     applied_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (module, version))"""
            ).format(schema)
        )
        rows = await (
            await conn.execute(sql.SQL("SELECT module, version, checksum FROM {}._ai_migrations").format(schema))
        ).fetchall()
        applied = {(r["module"], r["version"]): r["checksum"] for r in rows}

        for module, migrations in _registry.items():
            known = migrations[-1].version if migrations else 0
            newest = max([v for (m, v) in applied if m == module], default=0)
            if newest > known:
                raise RuntimeError(
                    f'tenant {org_key}: module "{module}" is at version {newest} but this code only knows up to {known}'
                )
            for m in migrations:
                total = checksum_of(m.sql)
                done = applied.get((module, m.version))
                if done is not None:
                    if done != total:
                        raise RuntimeError(
                            f'tenant {org_key}: migration "{module}" v{m.version} was changed after it was applied; '
                            "add a new version instead"
                        )
                    continue
                # Point the script at this tenant's schema, so "CREATE TABLE chunks" lands in the right place.
                await conn.execute(sql.SQL("SET LOCAL search_path TO {}, platform, public").format(schema))
                await conn.execute(m.sql)
                await conn.execute(
                    sql.SQL("INSERT INTO {}._ai_migrations (module, version, checksum) VALUES (%s, %s, %s)").format(
                        schema
                    ),
                    (module, m.version, total),
                )

    async def _migrate_one(self, org_key: str) -> bool:
        try:
            async with self._db.platform_tx() as conn:
                await self.ensure_tenant(conn, org_key)
        except Exception as err:  # noqa: BLE001 - recorded, and the tenant is skipped
            reason = scrub(str(err), 500)
            self._failed[org_key] = (reason, time.monotonic())
            self._ready.discard(org_key)
            log.error("tenant %s could not be migrated and is unavailable until fixed: %s", org_key, reason)
            return False
        self._failed.pop(org_key, None)
        self._ready.add(org_key)
        return True

    async def migrate_all(self) -> dict[str, int]:
        """Every tenant, one transaction each. A tenant that fails is logged, remembered and skipped (D-1l)."""
        rows = await self._db.platform_query("SELECT org_key FROM platform.orgs ORDER BY org_key")
        if not _registry:
            # No module has AI tables yet (true in step 5): nothing to do, and nothing is written to tenant schemas.
            self._ready.update(r["org_key"] for r in rows)
            return {"checked": len(rows), "failed": 0}
        failed = 0
        for r in rows:
            if not await self._migrate_one(r["org_key"]):
                failed += 1
        return {"checked": len(rows), "failed": failed}

    async def ensure_ready(self, org_key: str) -> bool:
        """True if this tenant may be served now. Migrates a tenant created after start-up on its first use (D-5f)."""
        if org_key in self._ready:
            return True
        failure = self._failed.get(org_key)
        if failure is not None and time.monotonic() - failure[1] < RETRY_FAILED_AFTER_S:
            return False
        if not _registry:
            self._ready.add(org_key)
            return True
        # One migration per tenant at a time in this process; other processes wait on the database lock instead.
        lock = self._locks.setdefault(org_key, asyncio.Lock())
        async with lock:
            # Re-check both outcomes: whoever held the lock may just have succeeded, or just failed. A fresh failure
            # holds for everyone queued behind it, so N waiting requests do not retry the migration N times.
            if org_key in self._ready:
                return True
            failure = self._failed.get(org_key)
            if failure is not None and time.monotonic() - failure[1] < RETRY_FAILED_AFTER_S:
                return False
            return await self._migrate_one(org_key)

    def is_ready(self, org_key: str) -> bool:
        """Quick, in-memory: is this tenant known to be up to date in this process?"""
        return not _registry or org_key in self._ready

    def failures(self) -> dict[str, str]:
        return {k: v[0] for k, v in self._failed.items()}


# ------------------------------------------------------------------------------------------ the migration lint
# The Python port of the control plane's migration-lint.ts (review item S8). Our migrations run at start-up while
# the previous release may still be serving, so a script that rewrites rows or tables, or takes a long write lock,
# becomes downtime for every tenant, and a destructive one breaks the release still running. A script may opt out of
# one rule with a comment that says why:  -- migration-lint: allow <rule> because <reason>

_COMMENT = re.compile(r"--[^\n]*")
_STRING = re.compile(r"'(?:[^']|'')*'")
_ALLOW = re.compile(r"--\s*migration-lint:\s*allow\s+([a-z-]+)\s+because\s+\S", re.IGNORECASE)


def lint_migration(script: str) -> list[str]:
    """One message per rule the script breaks. Empty means it is safe to run at start-up."""
    body = _STRING.sub("''", _COMMENT.sub(" ", script))
    allowed = {m.group(1).lower() for m in _ALLOW.finditer(script)}
    problems: list[str] = []

    def flag(rule: str, message: str) -> None:
        if rule not in allowed:
            problems.append(f"{rule}: {message}")

    if re.search(r"(^|;)\s*(UPDATE|DELETE\s+FROM)\b", body, re.IGNORECASE):
        flag("data-rewrite", "UPDATE/DELETE rewrites rows at start-up; use a separate backfill job")
    if re.search(r"\bALTER\s+COLUMN\s+\S+\s+(SET\s+DATA\s+)?TYPE\b", body, re.IGNORECASE):
        flag("column-type", "changing a column type rewrites the whole table")
    if re.search(r"\bDROP\s+(TABLE|COLUMN)\b", body, re.IGNORECASE) or re.search(
        r"\bALTER\s+TABLE\s+\S+\s+DROP\s+(?!CONSTRAINT|DEFAULT|NOT)", body, re.IGNORECASE
    ):
        flag("destructive", "dropping a table or column breaks the release that is still running")
    created = {
        m.group(1).replace('"', "").lower()
        for m in re.finditer(r"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(\"?[\w.]+\"?)", body, re.IGNORECASE)
    }
    for m in re.finditer(
        r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b[^;]*?\bON\s+(?:ONLY\s+)?(\"?[\w.]+\"?)", body, re.IGNORECASE
    ):
        table = m.group(1).replace('"', "").lower()
        if table not in created:
            flag(
                "index-existing-table",
                f'index on "{table}", which already holds data, blocks writes while it builds',
            )
    return problems
