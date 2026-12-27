"""The AI plane's per-tenant migrations (D-5f): checksums, newer-than-code, skip-and-record, first use, lint, role."""

import io
import json

import pytest

from eurus_ai.chassis.migrate import (
    Migration,
    Migrator,
    lint_migration,
    register_tenant_migrations,
    replace_tenant_migrations_for_tests,
)
from eurus_ai.migrate import run_migrate

from .conftest import settings_for

MODULE = "testmodule"


@pytest.fixture
def module():
    replace_tenant_migrations_for_tests(MODULE, [Migration(1, "CREATE TABLE notes (id uuid PRIMARY KEY, body text)")])
    yield
    replace_tenant_migrations_for_tests(MODULE, [])


async def tables(admin, org_key: str) -> set[str]:
    rows = await (
        await admin.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = %s", (f"t_{org_key}",)
        )
    ).fetchall()
    return {r[0] for r in rows}


async def test_tables_land_in_the_tenant_schema_once_with_their_checksum(client, tenants, admin, module):
    org_key, _ = await tenants.create()
    migrator = Migrator(client.app.state.chassis.db)
    assert await migrator.ensure_ready(org_key) is True
    assert {"notes", "_ai_migrations"} <= await tables(admin, org_key)
    # Running again changes nothing (the record says v1 is applied).
    m2 = Migrator(client.app.state.chassis.db)
    assert await m2.ensure_ready(org_key)
    rows = await (await admin.execute(f'SELECT module, version, checksum FROM "t_{org_key}"._ai_migrations')).fetchall()
    ours = [r for r in rows if r[0] == MODULE]  # other modules (ingestion, step 7) have their own rows
    assert [(r[0], r[1]) for r in ours] == [(MODULE, 1)] and len(ours[0][2]) == 64


async def test_an_edited_script_or_a_newer_database_makes_only_that_tenant_unavailable(client, tenants, admin, module):
    good, _ = await tenants.create()
    bad, _ = await tenants.create()
    db = client.app.state.chassis.db
    assert await Migrator(db).ensure_ready(bad)
    await admin.execute(f'UPDATE "t_{bad}"._ai_migrations SET checksum = %s', ("0" * 64,))
    migrator = Migrator(db)
    report = await migrator.migrate_all()
    assert report["failed"] >= 1
    assert "was changed after it was applied" in migrator.failures()[bad]
    assert good not in migrator.failures() and await migrator.ensure_ready(good)
    assert await migrator.ensure_ready(bad) is False, "not retried at once"

    newer, _ = await tenants.create()
    assert await Migrator(db).ensure_ready(newer)
    await admin.execute(
        f'INSERT INTO "t_{newer}"._ai_migrations (module, version, checksum) VALUES (%s, 2, %s)', (MODULE, "x")
    )
    m = Migrator(db)
    assert await m.ensure_ready(newer) is False
    assert "this code only knows up to 1" in m.failures()[newer]


async def test_a_tenant_without_its_schema_is_refused_not_created(client, admin, module):
    await admin.execute("INSERT INTO platform.orgs (org_id, org_key, name) VALUES (gen_random_uuid(), 'nosch3ma', 'x')")
    try:
        m = Migrator(client.app.state.chassis.db)
        assert await m.ensure_ready("nosch3ma") is False
        assert "schema does not exist" in m.failures()["nosch3ma"]
        row = await (await admin.execute("SELECT 1 FROM pg_namespace WHERE nspname = 't_nosch3ma'")).fetchone()
        assert row is None
    finally:
        await admin.execute("DELETE FROM platform.orgs WHERE org_key = 'nosch3ma'")


async def test_a_tenant_created_after_start_up_is_migrated_on_its_first_request(client, tenants, admin, signer, module):
    org_key, org_id = await tenants.create()
    from .conftest import bearer

    assert "notes" not in await tables(admin, org_key)
    res = await client.get("/api/v1/ai/context", headers=bearer(signer.tenant_token(org_key, org_id)))
    assert res.status_code == 200
    assert "notes" in await tables(admin, org_key)


async def test_the_migrate_role_reports_and_exits_1_when_a_tenant_fails(tenants, admin, module):
    ok_key, _ = await tenants.create()
    bad_key, _ = await tenants.create()
    await admin.execute(f'CREATE TABLE "t_{bad_key}".notes (other int)')  # the script will collide with this
    replace_tenant_migrations_for_tests(MODULE, [Migration(1, "CREATE TABLE notes (id uuid PRIMARY KEY, body text)")])
    out = io.StringIO()
    code = await run_migrate(settings_for(None, EURUS_AI_ROLE="migrate"), out)
    report = json.loads(out.getvalue())
    assert code == 1 and report["status"] == "failed" and bad_key in report["tenantsFailed"]
    assert ok_key not in report["tenantsFailed"]
    await admin.execute(f'DROP TABLE "t_{bad_key}".notes')
    out = io.StringIO()
    # Other test runs may leave broken tenants behind; only ours must now be fine.
    await run_migrate(settings_for(None, EURUS_AI_ROLE="migrate"), out)
    assert bad_key not in json.loads(out.getvalue())["tenantsFailed"]


def test_registration_rules_and_the_lint():
    with pytest.raises(ValueError, match="appears twice"):
        register_tenant_migrations(
            "dup", [Migration(1, "CREATE TABLE a (x int)"), Migration(1, "CREATE TABLE b (x int)")]
        )
    with pytest.raises(ValueError, match="fails the lint"):
        register_tenant_migrations("lint", [Migration(1, "DELETE FROM notes")])
    register_tenant_migrations("once", [Migration(1, "CREATE TABLE once_t (x int)")])
    try:
        with pytest.raises(ValueError, match="already registered"):
            register_tenant_migrations("once", [])
    finally:
        replace_tenant_migrations_for_tests("once", [])
    assert lint_migration("CREATE TABLE t (x int); CREATE INDEX ON t (x)") == []
    assert lint_migration("CREATE INDEX ix ON old_table (x)")[0].startswith("index-existing-table")
    assert lint_migration("ALTER TABLE t DROP COLUMN x")[0].startswith("destructive")
    assert lint_migration("ALTER TABLE t ALTER COLUMN x TYPE bigint")[0].startswith("column-type")
    assert lint_migration("-- migration-lint: allow data-rewrite because a one-off fix\nUPDATE t SET x = 1") == []
    assert lint_migration("CREATE TABLE t (x int REFERENCES u ON UPDATE CASCADE)") == []


async def test_requests_queued_behind_a_failed_first_use_migration_do_not_each_retry_it(client, tenants, admin, module):
    import asyncio

    org_key, _ = await tenants.create()
    await admin.execute(f'CREATE TABLE "t_{org_key}".notes (other int)')  # the migration will fail on this
    migrator = Migrator(client.app.state.chassis.db)
    runs = 0
    original = migrator.ensure_tenant

    async def counting(conn, key):
        nonlocal runs
        runs += 1
        await original(conn, key)

    migrator.ensure_tenant = counting
    results = await asyncio.gather(*(migrator.ensure_ready(org_key) for _ in range(5)))
    assert results == [False] * 5 and runs == 1
