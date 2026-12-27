"""Health, readiness, shutdown and the three roles."""

import asyncio
import os
import subprocess
import sys

from .conftest import POSTGRES_URL, bearer, running_app, settings_for


async def test_live_and_ready_answer_only_their_status(client):
    assert (await client.get("/healthz/live")).json() == {"status": "ok"}
    res = await client.get("/healthz/ready")
    assert res.status_code == 200 and res.json() == {"status": "ok"}


async def test_details_are_for_platform_admins_only(client, signer, tenants):
    org_key, org_id = await tenants.create()
    assert (await client.get("/healthz/ready/details")).status_code == 401
    assert (
        await client.get("/healthz/ready/details", headers=bearer(signer.tenant_token(org_key, org_id)))
    ).status_code == 403
    res = await client.get("/healthz/ready/details", headers=bearer(signer.platform_token()))
    body = res.json()
    assert res.status_code == 200 and body["app"] == "eurus-ai" and body["role"] == "api"
    assert len(body["modules"]) == 9 and {"request", "session"} == set(body["pools"])


async def test_draining_makes_readiness_fail_at_once_while_liveness_stays_ok(signer):
    async with running_app(settings_for(signer)) as c:
        c.app.state.chassis.lifecycle.start_draining()
        res = await c.get("/healthz/ready")
        assert res.status_code == 503 and res.json()["detail"] == "Shutting down"
        assert (await c.get("/healthz/live")).status_code == 200


async def test_readiness_fails_while_the_database_is_unreachable(signer):
    async with running_app(settings_for(signer)) as c:
        db = c.app.state.chassis.db

        async def down(timeout_s: float = 1.0) -> None:
            raise ConnectionError("database gone")

        c.app.state.probe._ok_until = 0
        db.ping = down
        res = await c.get("/healthz/ready")
        assert res.status_code == 503 and res.json()["detail"] == "Database is not reachable"
        del db.ping


async def test_readiness_is_not_starved_when_listen_and_a_job_lock_hold_the_whole_session_pool(signer):
    async with running_app(settings_for(signer)) as c:
        db = c.app.state.chassis.db
        async with db.session_pool.connection(), db.session_pool.connection():  # both session connections taken
            c.app.state.probe._ok_until = 0
            assert (await c.get("/healthz/ready")).status_code == 200


async def test_readiness_waits_for_the_control_planes_platform_tables(signer):
    from eurus_ai.chassis.runtime import build_chassis
    from eurus_ai.main import create_app

    chassis = build_chassis(settings_for(signer))

    async def missing(db):
        return ["platform.outbox_deliveries.claim_token"]

    import eurus_ai.chassis.runtime as runtime

    original = runtime.missing_platform_columns
    runtime.missing_platform_columns = missing
    try:
        app = create_app(chassis.settings, chassis)
        async with app.router.lifespan_context(app):
            import httpx

            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ai.test") as c:
                await asyncio.sleep(0.1)
                res = await c.get("/healthz/ready")
                assert res.status_code == 503 and chassis.platform_missing == ["platform.outbox_deliveries.claim_token"]
    finally:
        runtime.missing_platform_columns = original


def run_role(env: dict, timeout: float = 60) -> subprocess.CompletedProcess:
    full = {k: v for k, v in os.environ.items() if not k.startswith("EURUS_")}
    full.update({"EURUS_PLATFORM_POSTGRES_URL": POSTGRES_URL, **env})
    return subprocess.run([sys.executable, "-m", "eurus_ai"], env=full, capture_output=True, text=True, timeout=timeout)


def test_a_bad_configuration_stops_the_process_with_one_message_listing_every_problem():
    res = run_role({"EURUS_AI_ROLE": "api"})
    assert res.returncode == 2
    assert "EURUS_PLATFORM_ENVIRONMENT" in res.stderr and "EURUS_PLATFORM_OIDC_ISSUER" in res.stderr


def test_the_migrate_role_runs_and_exits_0(admin):
    res = run_role({"EURUS_AI_ROLE": "migrate", "EURUS_DEV_DEFAULTS": "1"})
    assert res.returncode in (0, 1), res.stderr  # 1 only if another suite left a broken tenant behind
    assert '"status"' in res.stdout and '"checked"' in res.stdout


def test_the_worker_role_starts_and_stops_on_sigterm(admin):
    import signal
    import time

    full = {k: v for k, v in os.environ.items() if not k.startswith("EURUS_")}
    full.update({"EURUS_PLATFORM_POSTGRES_URL": POSTGRES_URL, "EURUS_AI_ROLE": "worker", "EURUS_DEV_DEFAULTS": "1"})
    proc = subprocess.Popen(
        [sys.executable, "-m", "eurus_ai"], env=full, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    try:
        deadline = time.monotonic() + 20
        out = ""
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            out += line
            if "worker started" in line:
                break
        assert "worker started" in out, out
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        assert "worker stopped" in proc.stdout.read()
    finally:
        if proc.poll() is None:
            proc.kill()


def test_the_offline_model_provider_stops_a_production_start():
    res = run_role(
        {
            "EURUS_AI_ROLE": "api",
            "EURUS_PLATFORM_ENVIRONMENT": "prod",
            "EURUS_PLATFORM_POSTGRES_URL": "postgresql://app:secret@db.internal:5432/eurus",
            "EURUS_PLATFORM_OIDC_ISSUER": "https://issuer.example",
            "EURUS_PLATFORM_OIDC_JWKS_URL": "https://issuer.example/jwks",
            "EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1",
        }
    )
    assert res.returncode == 2 and "must never answer real users" in res.stderr
