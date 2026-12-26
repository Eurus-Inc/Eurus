"""The outbox beyond the shared cases: publishing rules, the worker loop, run limits, lost leases and shutdown."""

import asyncio
import time

import pytest

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.outbox import Consumer, TenantMismatchError, publish
from eurus_ai.chassis.runtime import build_chassis
from eurus_ai.worker import Worker

from .conftest import settings_for


@pytest.fixture
async def setup(client, tenants, admin):
    """A tenant, a fresh event type and consumer names, and clean-up of everything they leave behind."""
    org_key, _ = await tenants.create()
    event_type = f"eurus.test.{uuid7().replace('-', '')[-10:]}.v1"
    names: list[str] = []
    yield client.app.state.chassis, org_key, event_type, names
    for n in names:
        await admin.execute("DELETE FROM platform.outbox_deliveries WHERE consumer = %s", (n,))
        await admin.execute("DELETE FROM platform.outbox_consumers WHERE name = %s", (n,))
    await admin.execute("DELETE FROM platform.outbox WHERE type = %s", (event_type,))


async def emit(chassis, org_key: str, event_type: str, n: int = 1) -> list[str]:
    ids = []
    async with chassis.db.platform_tx() as tx:
        for i in range(n):
            ids.append(
                await publish(tx, org_key=org_key, type=event_type, subject=f"{org_key}/thing/{i}", data={"i": i})
            )
    return ids


async def state_of(admin, consumer: str, event_id: str):
    return await (
        await admin.execute(
            "SELECT state, attempts, last_error FROM platform.outbox_deliveries WHERE consumer = %s AND event_id = %s",
            (consumer, event_id),
        )
    ).fetchone()


async def test_publish_refuses_a_subject_that_does_not_name_its_tenant(client):
    db = client.app.state.chassis.db
    for org_key, subject in (("acme", "x"), ("acme", "acmex/1"), ("acme", "other/acme/1"), ("Bad Key", "Bad Key/1")):
        with pytest.raises(TenantMismatchError):
            async with db.platform_tx() as tx:
                await publish(tx, org_key=org_key, type="eurus.test.v1", subject=subject, data={})


async def test_a_published_event_commits_or_rolls_back_with_its_transaction(setup, admin):
    chassis, org_key, event_type, _ = setup
    with pytest.raises(RuntimeError):
        async with chassis.db.platform_tx() as tx:
            await publish(tx, org_key=org_key, type=event_type, subject=f"{org_key}/x", data={})
            raise RuntimeError("the change failed")
    assert (
        await (await admin.execute("SELECT count(*) FROM platform.outbox WHERE type = %s", (event_type,))).fetchone()
    )[0] == 0


async def test_a_short_handler_gets_the_tenant_and_a_transaction_pinned_to_its_schema(setup, admin):
    chassis, org_key, event_type, names = setup
    seen = []

    async def handler(event, ctx, conn):
        row = await (await conn.execute("SELECT current_schema() AS s")).fetchone()
        seen.append((ctx.org_key, ctx.user_id, row["s"]))

    c = Consumer.short(f"t-short-{uuid7()[-8:]}", [event_type], handler)
    names.append(c.name)
    await emit(chassis, org_key, event_type)
    assert await chassis.outbox.poll(c) == 1
    assert seen == [(org_key, f"system:{c.name}", f"t_{org_key}")]


async def make_due(admin, consumer: str) -> None:
    await admin.execute("UPDATE platform.outbox_deliveries SET available_at = now() WHERE consumer = %s", (consumer,))


@pytest.mark.parametrize("path", ["short", "lease"])
async def test_events_of_a_disabled_tenant_wait_without_using_attempts_and_run_once_it_is_back(setup, admin, path):
    chassis, org_key, event_type, names = setup
    calls = []

    async def handler(event, ctx, conn):
        calls.append(event.id)

    async def compute(event, ctx, lease):
        return None

    async def apply(event, ctx, result, conn):
        calls.append(event.id)

    name = f"t-disabled-{path}-{uuid7()[-8:]}"
    if path == "short":
        c = Consumer.short(name, [event_type], handler)
    else:
        c = Consumer.lease(name, [event_type], compute, apply)
    names.append(c.name)
    await admin.execute("UPDATE platform.orgs SET status = 'disabled' WHERE org_key = %s", (org_key,))
    [eid] = await emit(chassis, org_key, event_type)
    chassis.outbox._orgs.clear()
    # Far more passes than the 5-attempt cap: a disabled tenant must never get its events parked.
    for _ in range(8):
        await chassis.outbox.poll(c)
        await make_due(admin, c.name)
    row = await state_of(admin, c.name, eid)
    assert calls == [] and row[0] == "pending" and row[1] == 0 and "TenantNotActiveError" in row[2]
    await admin.execute("UPDATE platform.orgs SET status = 'active' WHERE org_key = %s", (org_key,))
    chassis.outbox._orgs.clear()
    await chassis.outbox.poll(c)
    assert calls == [eid] and (await state_of(admin, c.name, eid))[0] == "applied"


async def test_a_long_run_is_not_applied_if_the_tenant_was_disabled_while_it_computed(setup, admin):
    chassis, org_key, event_type, names = setup
    applied = []

    async def compute(event, ctx, lease):
        # The organisation is disabled while the work runs.
        await admin.execute("UPDATE platform.orgs SET status = 'disabled' WHERE org_key = %s", (org_key,))
        return "result"

    async def apply(event, ctx, result, conn):
        applied.append(result)

    c = Consumer.lease(f"t-midway-{uuid7()[-8:]}", [event_type], compute, apply)
    names.append(c.name)
    [eid] = await emit(chassis, org_key, event_type)
    chassis.outbox._orgs.clear()
    await chassis.outbox.poll(c)
    row = await state_of(admin, c.name, eid)
    assert applied == [] and row[0] == "pending" and row[1] == 0, "not applied, and no attempt used"


async def test_a_new_tenants_first_event_migrates_its_ai_tables_before_the_handler_runs(setup, admin, tenants):
    from eurus_ai.chassis.migrate import Migration, replace_tenant_migrations_for_tests

    chassis, _, event_type, names = setup
    org_key, _ = await tenants.create()  # created after start-up: nothing has migrated it yet
    seen = []

    async def handler(event, ctx, conn):
        row = await (await conn.execute("SELECT to_regclass('worker_notes')::text AS t")).fetchone()
        seen.append(row["t"])

    replace_tenant_migrations_for_tests("workertest", [Migration(1, "CREATE TABLE worker_notes (x int)")])
    try:
        c = Consumer.short(f"t-firstuse-{uuid7()[-8:]}", [event_type], handler)
        names.append(c.name)
        [eid] = await emit(chassis, org_key, event_type)
        await chassis.outbox.poll(c)  # waits, and migrates the tenant outside the transaction
        await chassis.outbox.poll(c)  # due again at once: runs on the migrated schema
        assert seen == ["worker_notes"] and (await state_of(admin, c.name, eid))[0] == "applied"
    finally:
        replace_tenant_migrations_for_tests("workertest", [])


async def test_a_handler_that_hits_a_foreign_cancellation_is_an_ordinary_failure(setup, admin):
    chassis, org_key, event_type, names = setup

    async def handler(event, ctx, conn):
        raise asyncio.CancelledError()  # for example, a shared client closed under it

    c = Consumer.short(f"t-cancel-{uuid7()[-8:]}", [event_type], handler)
    names.append(c.name)
    [eid] = await emit(chassis, org_key, event_type)
    await chassis.outbox.poll(c)
    row = await state_of(admin, c.name, eid)
    assert row[0] == "pending" and row[1] == 1, "recorded as a failure; the caller carries on"


async def test_a_lease_compute_failure_backs_off_with_no_transaction_held(setup, admin):
    chassis, org_key, event_type, names = setup

    async def compute(event, ctx, lease):
        raise RuntimeError("the parser failed")

    async def apply(event, ctx, result, conn):
        raise AssertionError("never applied")

    c = Consumer.lease(f"t-cfail-{uuid7()[-8:]}", [event_type], compute, apply)
    names.append(c.name)
    [eid] = await emit(chassis, org_key, event_type)
    await chassis.outbox.poll(c)
    row = await state_of(admin, c.name, eid)
    assert row[0] == "pending" and row[1] == 1 and row[2].startswith("RuntimeError: the parser failed")


async def test_a_handler_over_its_run_limit_is_cancelled_and_counted_as_a_failure(setup, admin):
    chassis, org_key, event_type, names = setup
    cancelled = asyncio.Event()

    async def compute(event, ctx, lease):
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def apply(event, ctx, result, conn):
        raise AssertionError("never applied")

    c = Consumer.lease(f"t-limit-{uuid7()[-8:]}", [event_type], compute, apply, max_run_seconds=1)
    names.append(c.name)
    [eid] = await emit(chassis, org_key, event_type)
    started = time.monotonic()
    await chassis.outbox.poll(c)
    assert time.monotonic() - started < 5 and cancelled.is_set()
    row = await state_of(admin, c.name, eid)
    assert row[0] == "pending" and row[1] == 1 and row[2].startswith("RunLimitExceeded")


async def test_a_lost_lease_cancels_the_running_work_at_the_next_heartbeat(setup, admin, monkeypatch):
    chassis, org_key, event_type, names = setup
    cancelled = asyncio.Event()
    started = asyncio.Event()

    async def compute(event, ctx, lease):
        started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    async def apply(event, ctx, result, conn):
        raise AssertionError("never applied")

    c = Consumer.lease(f"t-lost-{uuid7()[-8:]}", [event_type], compute, apply)
    names.append(c.name)
    [eid] = await emit(chassis, org_key, event_type)
    await chassis.outbox.register(c)
    await chassis.outbox.enrol(c)
    # A faster heartbeat for this test only; the lease itself stays a real 60 s one.
    monkeypatch.setattr(Consumer, "heartbeat_seconds", property(lambda self: 0.2))
    run = asyncio.ensure_future(chassis.outbox.run_lease(c))
    await asyncio.wait_for(started.wait(), 5)
    await admin.execute(
        "UPDATE platform.outbox_deliveries SET claim_token = gen_random_uuid() WHERE consumer = %s AND event_id = %s",
        (c.name, eid),
    )  # someone else holds it now
    assert await asyncio.wait_for(run, 5) == "lost"
    assert cancelled.is_set()


async def test_the_worker_runs_consumers_independently_and_stops_within_the_grace_period(tenants, admin, signer):
    org_key, _ = await tenants.create()
    slow_type = f"eurus.test.slow{uuid7()[-6:]}.v1"
    quick_type = f"eurus.test.quick{uuid7()[-6:]}.v1"
    quick_done: list[str] = []
    slow_started = asyncio.Event()
    slow_cancelled = asyncio.Event()

    async def slow_compute(event, ctx, lease):
        slow_started.set()
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            slow_cancelled.set()
            raise

    async def slow_apply(event, ctx, result, conn):
        raise AssertionError("never applied")

    async def quick(event, ctx, conn):
        quick_done.append(event.id)

    slow = Consumer.lease(f"t-slow-{uuid7()[-8:]}", [slow_type], slow_compute, slow_apply, poll_ms=100)
    fast = Consumer.short(f"t-quick-{uuid7()[-8:]}", [quick_type], quick, poll_ms=100)
    chassis = build_chassis(settings_for(None, EURUS_AI_ROLE="worker", EURUS_AI_SHUTDOWN_GRACE_MS="500"))
    worker = Worker(chassis, [slow, fast])
    run = asyncio.ensure_future(worker.run())
    try:
        for _ in range(300):
            if chassis.platform_ready:
                break
            await asyncio.sleep(0.05)
        assert chassis.platform_ready
        await emit(chassis, org_key, slow_type)
        await asyncio.wait_for(slow_started.wait(), 10)
        ids = await emit(chassis, org_key, quick_type, 3)
        for _ in range(100):
            if len(quick_done) == 3:
                break
            await asyncio.sleep(0.05)
        assert sorted(quick_done) == sorted(ids), "a slow handler does not hold up another consumer"
        started = time.monotonic()
        worker.stop()
        assert chassis.lifecycle.draining
        await asyncio.wait_for(run, 5)
        assert time.monotonic() - started < 3 and slow_cancelled.is_set()
        # The cancelled run wrote nothing, and handed its delivery back at once without using an attempt.
        row = await (
            await admin.execute(
                "SELECT state, claim_token, attempts, available_at <= now() FROM platform.outbox_deliveries"
                " WHERE consumer = %s",
                (slow.name,),
            )
        ).fetchone()
        assert row[0] == "pending" and row[1] is None and row[2] == 0 and row[3] is True
    finally:
        if not run.done():
            worker.stop()
            await asyncio.gather(run, return_exceptions=True)
        for n in (slow.name, fast.name):
            await admin.execute("DELETE FROM platform.outbox_deliveries WHERE consumer = %s", (n,))
            await admin.execute("DELETE FROM platform.outbox_consumers WHERE name = %s", (n,))
        await admin.execute("DELETE FROM platform.outbox WHERE type = ANY(%s)", ([slow_type, quick_type],))


def test_consumer_settings_are_checked():
    async def h(e, c, x):
        return None

    with pytest.raises(ValueError, match="lease_seconds"):
        Consumer.short("x", ["t"], h, lease_seconds=5)
    with pytest.raises(ValueError, match="needs `compute` and `apply`"):
        Consumer(name="x", types=("t",), path="lease")
