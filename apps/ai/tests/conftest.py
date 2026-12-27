"""Shared test setup: a real PostgreSQL (the same one the control plane's tests use), real tables, throw-away tenants.

Nothing is mocked that can be real. The platform tables come from the control plane's own migration text
(apps/control/src/chassis/migrate.ts), read here at test time: the AI plane never creates them itself (D-5e, R7), and a
copy kept in this folder would drift. Each test gets fresh tenants with random keys, removed at the end.
"""

import os

# Before any app module is imported: tests run with laptop defaults and drive the background work by hand.
os.environ.setdefault("EURUS_DEV_DEFAULTS", "1")
os.environ.setdefault("EURUS_AI_BACKGROUND_DISABLED", "1")
# The offline `local` model provider (step 6); never allowed in civic or prod.
os.environ.setdefault("EURUS_MODEL_GATEWAY_TEST_ADAPTERS", "1")

import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.runtime import build_chassis
from eurus_ai.chassis.settings import load_settings
from eurus_ai.main import create_app

REPO = Path(__file__).resolve().parents[3]
POSTGRES_URL = os.environ.get("EURUS_PLATFORM_POSTGRES_URL", "postgresql://eurus:eurus@localhost:5432/eurus")
ISSUER = "http://test-issuer"
PLATFORM_LOCK = 7340001  # the control plane's platform-migration lock, so the two test suites never collide


def control_platform_sql() -> str:
    """The control chassis's PLATFORM_SQL, exactly as the control plane runs it."""
    source = (REPO / "apps/control/src/chassis/migrate.ts").read_text()
    match = re.search(r"const PLATFORM_SQL = `(.*?)`;", source, re.DOTALL)
    assert match, "PLATFORM_SQL not found in the control plane's migrate.ts"
    return match.group(1)


@pytest.fixture(scope="session")
async def admin():
    """A plain connection for test setup and for looking at rows directly. Applies the platform tables once."""
    conn = await psycopg.AsyncConnection.connect(POSTGRES_URL, autocommit=True)
    async with conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(%s)", (PLATFORM_LOCK,))
        await conn.execute(control_platform_sql())
    yield conn
    await conn.close()


class Tenants:
    """Creates organisations the way the control plane does (a platform.orgs row and an empty schema)."""

    def __init__(self, admin: psycopg.AsyncConnection) -> None:
        self._admin = admin
        self.created: list[str] = []

    async def create(self, status: str = "active") -> tuple[str, str]:
        org_key = "t" + secrets.token_hex(5)
        org_id = uuid7()
        await self._admin.execute(
            "INSERT INTO platform.orgs (org_id, org_key, name, status) VALUES (%s, %s, %s, %s)",
            (org_id, org_key, f"Org {org_key}", status),
        )
        await self._admin.execute(f'CREATE SCHEMA "t_{org_key}"')
        self.created.append(org_key)
        return org_key, org_id

    async def cleanup(self) -> None:
        for k in self.created:
            await self._admin.execute(f'DROP SCHEMA IF EXISTS "t_{k}" CASCADE')
            await self._admin.execute(
                "DELETE FROM platform.outbox_deliveries"
                " WHERE event_id IN (SELECT id FROM platform.outbox WHERE org_key = %s)",
                (k,),
            )
            await self._admin.execute("DELETE FROM platform.outbox WHERE org_key = %s", (k,))
            await self._admin.execute("DELETE FROM platform.orgs WHERE org_key = %s", (k,))


@pytest.fixture
async def tenants(admin):
    t = Tenants(admin)
    yield t
    await t.cleanup()


class Signer:
    """A throw-away ES256 key for this test run, so tests can mint tokens like a sign-in provider."""

    def __init__(self) -> None:
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.public_pem = (
            self.private_key.public_key()
            .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            .decode()
        )
        self.public_jwk = {**jwt.algorithms.ECAlgorithm.to_jwk(self.private_key.public_key(), as_dict=True)}
        self.public_jwk.update(alg="ES256", use="sig", kid="test-key")

    def token(self, claims: dict[str, Any], *, kid: str | None = None) -> str:
        headers = {"kid": kid} if kid else None
        return jwt.encode(claims, self.private_key, algorithm="ES256", headers=headers)

    def tenant_token(self, org_key: str, org_id: str, roles: list[str] | None = None, **extra: Any) -> str:
        now = int(time.time())
        claims = {
            "iss": ISSUER,
            "aud": "eurus-api",
            "sub": extra.pop("sub", uuid7()),
            "iat": now,
            "exp": now + 300,
            "eurus.tid": org_key,
            "eurus.oid": org_id,
            "eurus.roles": roles or ["User"],
        }
        claims.update(extra)
        return self.token(claims)

    def platform_token(self) -> str:
        now = int(time.time())
        return self.token(
            {
                "iss": ISSUER,
                "aud": "eurus-api",
                "sub": uuid7(),
                "iat": now,
                "exp": now + 300,
                "eurus.tid": "_platform",
                "eurus.roles": ["PlatformAdmin"],
            }
        )


@pytest.fixture(scope="session")
def signer() -> Signer:
    return Signer()


def settings_for(signer: Signer | None = None, **env: str):
    """Settings as a test run would have them, with overrides."""
    base = {
        "EURUS_DEV_DEFAULTS": "1",
        "EURUS_PLATFORM_POSTGRES_URL": POSTGRES_URL,
        "EURUS_PLATFORM_OIDC_ISSUER": ISSUER,
        "EURUS_AI_BACKGROUND_DISABLED": "1",
    }
    if signer is not None:
        base["EURUS_PLATFORM_JWT_PUBLIC_KEY"] = signer.public_pem
    base.update(env)
    return load_settings(base)


@asynccontextmanager
async def running_app(settings, **chassis_options):
    """The real app with its real start-up and shutdown, answering requests in memory (no network port)."""
    chassis = build_chassis(settings, **chassis_options)
    app = create_app(settings, chassis)
    async with app.router.lifespan_context(app):
        assert await chassis.wait_until_platform_ready(15), f"platform not ready: {chassis.platform_missing}"
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://ai.test") as client:
            client.app = app  # type: ignore[attr-defined]
            yield client


@pytest.fixture(scope="session")
async def client(admin, signer):
    """One running app for the whole session (most tests only send requests)."""
    async with running_app(settings_for(signer)) as c:
        yield c


def bearer(token: str) -> dict[str, str]:
    return {"authorization": f"Bearer {token}"}
