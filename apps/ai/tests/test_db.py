"""The database layer: tenant pinning (R2), bounded waits (R6), session state only on the session pool (R12)."""

import asyncio
import time

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from eurus_ai.chassis.db import Database
from eurus_ai.chassis.errors import as_problem
from eurus_ai.chassis.tenant import TenantContext

from .conftest import POSTGRES_URL, settings_for


@pytest.fixture
async def make_db():
    made: list[Database] = []

    async def make(**env) -> Database:
        db = Database(settings_for(None, **env))
        await db.open()
        await db.request_pool.wait(5)
        made.append(db)
        return db

    yield make
    for db in made:
        await db.close()


async def test_a_reused_connection_sees_only_the_tenant_of_the_current_transaction(make_db, tenants, admin):
    db = await make_db(EURUS_AI_DB_POOL_MAX="1")  # one connection: tenant B must reuse the one tenant A used
    a_key, a_id = await tenants.create()
    b_key, b_id = await tenants.create()
    await admin.execute(f'CREATE TABLE "t_{a_key}".only_a (x int)')
    a = TenantContext.for_job(a_key, a_id, "test")
    b = TenantContext.for_job(b_key, b_id, "test")
    async with db.tenant_tx(a) as tx:
        row = await (await tx.execute("SELECT current_schema() AS s, to_regclass('only_a') AS t")).fetchone()
        assert row["s"] == f"t_{a_key}" and row["t"] is not None
        pid_a = (await (await tx.execute("SELECT pg_backend_pid() AS p")).fetchone())["p"]
    async with db.tenant_tx(b) as tx:
        row = await (
            await tx.execute(
                "SELECT current_schema() AS s, to_regclass('only_a') AS t, current_setting('app.tenant') AS tenant,"
                " pg_backend_pid() AS p"
            )
        ).fetchone()
        assert row["p"] == pid_a, "the same server connection was reused"
        assert row["s"] == f"t_{b_key}" and row["t"] is None and row["tenant"] == b_key
    # Outside a transaction nothing of either tenant is left on the connection.
    rows = await db.platform_query("SELECT current_setting('search_path') AS p")
    assert a_key not in rows[0]["p"] and b_key not in rows[0]["p"]


def test_an_invalid_org_key_never_reaches_sql():
    with pytest.raises(ValueError):
        TenantContext.for_job('x"; DROP SCHEMA public; --', "o", "test")


async def test_every_connection_carries_the_limits_and_no_prepared_statements(make_db):
    db = await make_db()
    async with db.request_pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT current_setting('statement_timeout') AS st, current_setting('lock_timeout') AS lt,"
                " current_setting('idle_in_transaction_session_timeout') AS it,"
                " current_setting('application_name') AS app"
            )
        ).fetchone()
        assert (row["st"], row["lt"], row["it"], row["app"]) == ("15s", "3s", "30s", "eurus-ai-api")
        # No automatic server-side prepared statements, so a transaction pooler can be added later (D-5l).
        assert conn.prepare_threshold is None


async def test_a_statement_behind_a_held_lock_gives_up_and_maps_to_503(make_db, admin):
    db = await make_db(EURUS_AI_DB_LOCK_TIMEOUT_MS="300")
    await admin.execute("CREATE TABLE IF NOT EXISTS public.lock_probe (id int PRIMARY KEY)")
    await admin.execute("INSERT INTO public.lock_probe VALUES (1) ON CONFLICT DO NOTHING")
    holder = await psycopg.AsyncConnection.connect(POSTGRES_URL, autocommit=False)
    try:
        await holder.execute("SELECT * FROM public.lock_probe WHERE id = 1 FOR UPDATE")
        started = time.monotonic()
        with pytest.raises(psycopg.errors.LockNotAvailable) as err:
            async with db.platform_tx() as tx:
                await tx.execute("UPDATE public.lock_probe SET id = 1 WHERE id = 1")
        assert time.monotonic() - started < 2, "it gave up at the lock limit instead of waiting"
        problem = as_problem(err.value)
        assert problem and problem.status == 503 and problem.retry_after_seconds == 1
    finally:
        await holder.rollback()
        await holder.close()


async def test_a_runaway_statement_is_cancelled(make_db):
    db = await make_db(EURUS_AI_DB_STATEMENT_TIMEOUT_MS="200")
    with pytest.raises(psycopg.errors.QueryCanceled):
        await db.platform_query("SELECT pg_sleep(2)")


async def test_waiting_for_a_connection_is_bounded_and_maps_to_503(make_db):
    db = await make_db(EURUS_AI_DB_POOL_MAX="1", EURUS_AI_DB_POOL_TIMEOUT_MS="200")
    async with db.request_pool.connection():
        with pytest.raises(PoolTimeout) as err:
            await db.platform_query("SELECT 1")
    assert as_problem(err.value).status == 503


async def test_session_locks_live_on_the_session_pool_and_exclude_other_processes(make_db, admin):
    one, two = await make_db(), await make_db()
    key = 7349999
    async with one.with_session_lock(key) as got:
        assert got is True
        row = await (
            await admin.execute(
                """SELECT a.application_name FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
                    WHERE l.locktype = 'advisory' AND l.objid = %s AND l.granted""",
                (key,),
            )
        ).fetchone()
        assert row[0] == "eurus-ai-api-session", "the lock is held by a session-pool connection (R12)"
        async with two.with_session_lock(key) as other:
            assert other is False
    async with two.with_session_lock(key) as again:
        assert again is True, "released when the block ended"


async def test_listen_receives_notifications_on_the_session_pool(make_db, admin):
    db = await make_db()
    received: list[str] = []

    async def listen() -> None:
        async for payload in db.listen("eurus_test_channel"):
            received.append(payload)
            return

    task = asyncio.ensure_future(listen())
    for _ in range(50):
        await asyncio.sleep(0.05)
        await admin.execute("SELECT pg_notify('eurus_test_channel', 'hello')")
        if received:
            break
    await asyncio.wait_for(task, 5)
    assert received == ["hello"]
    with pytest.raises(ValueError):
        async for _ in db.listen("bad channel; DROP"):
            pass
