"""Token checks beyond the shared cases: the tenant comes only from the token (R1), fail closed, outages are 503."""

import pytest
from fastapi import APIRouter, Depends, FastAPI

from eurus_ai.chassis.auth import require, unguarded_routes

from .conftest import bearer, running_app, settings_for


async def test_the_probe_route_answers_the_token_tenant_and_its_pinned_schema(client, tenants, signer):
    org_key, org_id = await tenants.create()
    res = await client.get(
        "/api/v1/ai/context", headers=bearer(signer.tenant_token(org_key, org_id, ["User"], sub="u-1"))
    )
    assert res.status_code == 200
    assert res.json() == {
        "orgKey": org_key,
        "orgId": org_id,
        "userId": "u-1",
        "roles": ["User"],
        "schema": f"t_{org_key}",
    }


async def test_a_tenant_named_in_a_header_query_or_body_is_ignored(client, tenants, signer):
    mine, mine_id = await tenants.create()
    other, _ = await tenants.create()
    headers = {**bearer(signer.tenant_token(mine, mine_id)), "x-eurus-tenant": other, "x-org-key": other}
    res = await client.get(f"/api/v1/ai/context?orgKey={other}&eurus.tid={other}", headers=headers)
    assert res.status_code == 200 and res.json()["orgKey"] == mine and res.json()["schema"] == f"t_{mine}"


async def test_a_disabled_organisation_is_refused_within_the_cache_time(client, tenants, signer, admin):
    org_key, org_id = await tenants.create()
    token = signer.tenant_token(org_key, org_id)
    assert (await client.get("/api/v1/ai/context", headers=bearer(token))).status_code == 200
    await admin.execute("UPDATE platform.orgs SET status = 'disabled' WHERE org_key = %s", (org_key,))
    auth = client.app.state.chassis.auth
    auth._org_cache.clear()  # the 10 s cache has passed
    res = await client.get("/api/v1/ai/context", headers=bearer(token))
    assert res.status_code == 403 and res.json()["code"] == "EUR-ORG-0403"


async def test_when_the_database_cannot_confirm_the_organisation_the_answer_is_503(signer, tenants, admin):
    org_key, org_id = await tenants.create()
    async with running_app(settings_for(signer)) as c:
        auth = c.app.state.chassis.auth

        async def broken(*args, **kwargs):
            raise ConnectionError("database gone")

        auth._db.platform_query = broken  # only the auth's view of the database breaks
        res = await c.get("/api/v1/ai/context", headers=bearer(signer.tenant_token(org_key, org_id)))
        assert res.status_code == 503 and int(res.headers["retry-after"]) > 0
        del auth._db.platform_query


async def test_an_unexpected_error_while_checking_the_token_is_503_never_401(signer, tenants):
    org_key, org_id = await tenants.create()
    async with running_app(settings_for(signer)) as c:

        class Surprise:
            async def get_key(self, kid, alg):
                raise TypeError("library surprise")

            def age_seconds(self):
                return None

        c.app.state.chassis.auth._keys = Surprise()
        res = await c.get("/api/v1/ai/context", headers=bearer(signer.tenant_token(org_key, org_id)))
        assert res.status_code == 503


async def test_no_key_configured_is_503_not_401(tenants):
    async with running_app(settings_for(None)) as c:
        res = await c.get("/api/v1/ai/context", headers=bearer("x.y.z"))
        assert res.status_code == 503 and res.json()["code"] == "EUR-API-0503"


async def test_a_tenant_whose_migration_failed_gets_503(client, tenants, signer):
    org_key, org_id = await tenants.create()
    migrator = client.app.state.chassis.migrator
    migrator._failed[org_key] = ("broken on purpose", 10**12)
    try:
        res = await client.get("/api/v1/ai/context", headers=bearer(signer.tenant_token(org_key, org_id)))
        assert res.status_code == 503 and int(res.headers["retry-after"]) == 60
    finally:
        migrator._failed.pop(org_key, None)


def test_routes_that_cannot_carry_a_permission_are_refused_too():
    # FastAPI's own /docs and /openapi.json are plain Starlette routes: no dependency can guard them.
    flagged = unguarded_routes(FastAPI())
    assert "Route /docs" in flagged and "Route /openapi.json" in flagged


def test_a_route_that_names_no_permission_stops_start_up():
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    router = APIRouter()

    @router.get("/api/v1/forgot")
    async def forgot() -> dict:
        return {}

    guarded = APIRouter()

    @guarded.get("/api/v1/fine", dependencies=[Depends(require("ai.context.read"))])
    async def fine() -> dict:
        return {}

    outer = APIRouter()
    outer.include_router(router)
    app.include_router(outer)
    app.include_router(guarded)
    assert unguarded_routes(app) == ["GET /api/v1/forgot"], "found inside a nested router, and only that one"


async def test_the_real_app_has_no_unguarded_route(client):
    assert unguarded_routes(client.app) == []


async def test_a_body_without_credentials_is_refused_before_it_is_read(client):
    res = await client.post("/api/v1/ai/context", content=b"x" * 1000)
    assert res.status_code == 401 and res.headers["content-type"].startswith("application/problem+json")
    assert res.headers["x-request-id"] == res.json()["requestId"]


@pytest.mark.parametrize("roles", [["Auditor"], ["OrgAdmin"], ["ExternalUser"]])
async def test_every_member_role_may_read_its_own_context(client, tenants, signer, roles):
    org_key, org_id = await tenants.create()
    res = await client.get("/api/v1/ai/context", headers=bearer(signer.tenant_token(org_key, org_id, roles)))
    assert res.status_code == 200


async def test_every_route_except_health_refuses_a_caller_without_a_token(client):
    """A black-box backstop for the check above: ask every route of the real app without credentials."""
    from fastapi.routing import APIRoute

    def paths(routes):
        for r in routes:
            if isinstance(r, APIRoute):
                yield r.path, sorted(r.methods)[0]
            elif hasattr(r, "original_router"):
                yield from (
                    (p if p.startswith(r.include_context.prefix) else r.include_context.prefix + p, m)
                    for p, m in paths(r.original_router.routes)
                )

    seen = list(paths(client.app.routes))
    assert len(seen) >= 4
    for path, method in seen:
        res = await client.request(method, path)
        if path in ("/healthz/live", "/healthz/ready"):
            assert res.status_code in (200, 503), path
        else:
            assert res.status_code == 401, path
