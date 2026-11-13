import httpx
from conftest import index_document

from eurus_ai.chassis.ids import uuid7
from eurus_ai.main import create_app

LEAVE = b"# Leave\n\nEmployees get 25 days of annual leave each year.\n"


async def client_for(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://ai")


async def test_search_needs_a_valid_tenant_token(db, platform, tenant):
    async with await client_for(create_app()) as c:
        body = {"query": "leave", "datasetIds": [str(uuid7())]}
        assert (await c.post("/api/v1/search", json=body)).status_code == 401
        cases = {
            "garbage": "not-a-jwt",
            "expired": tenant.token(exp_in=-600),
            "audience": tenant.token(aud="someone-else"),
            "issuer": tenant.token(iss="http://evil"),
            "unknown tenant": platform.token("nosuchorg", str(uuid7()), ("User",)),
            "org id mismatch": platform.token(tenant.org_key, str(uuid7()), ("User",)),
        }
        for name, token in cases.items():
            res = await c.post("/api/v1/search", json=body, headers={"Authorization": f"Bearer {token}"})
            assert res.status_code == 401, name
            assert res.headers["content-type"].startswith("application/problem+json"), name
            assert res.json()["code"] == "EUR-API-0401", name


async def test_a_platform_token_has_no_tenant_so_tenant_routes_refuse_it(db, platform):
    async with await client_for(create_app()) as c:
        token = platform.token("_platform", None, ("PlatformAdmin",))
        res = await c.post(
            "/api/v1/search",
            json={"query": "x", "datasetIds": [str(uuid7())]},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert res.status_code == 403 and res.json()["code"] == "EUR-API-0403"


async def test_search_returns_ranked_chunks_for_the_callers_tenant(db, platform, make_tenant):
    a, b = make_tenant(), make_tenant()
    dataset = str(uuid7())
    doc, _ = await index_document(db, platform, a, dataset, "Leave policy", "text/markdown", LEAVE)
    async with await client_for(create_app()) as c:
        body = {"query": "how many days of annual leave", "datasetIds": [dataset]}
        res = await c.post("/api/v1/search", json=body, headers={"Authorization": f"Bearer {a.token()}"})
        assert res.status_code == 200
        (item,) = res.json()["items"]
        assert item["documentId"] == doc and item["title"] == "Leave policy" and "25 days" in item["content"]
        theirs = await c.post("/api/v1/search", json=body, headers={"Authorization": f"Bearer {b.token()}"})
        assert theirs.json() == {"items": []}
        assert (
            await c.post("/api/v1/search", json={**body, "extra": 1}, headers={"Authorization": f"Bearer {a.token()}"})
        ).status_code == 400


async def test_readiness_checks_its_own_database_and_lists_modules(db):
    async with await client_for(create_app()) as c:
        assert (await c.get("/healthz/live")).status_code == 200
        ready = await c.get("/healthz/ready")
        assert ready.status_code == 200 and len(ready.json()["modules"]) == 9


async def test_a_token_whose_org_id_is_not_a_uuid_is_a_401_not_a_500(db, platform, tenant):
    async with await client_for(create_app()) as c:
        bad = platform.token(tenant.org_key, "x" * 36, ("User",))
        res = await c.post(
            "/api/v1/search",
            json={"query": "x", "datasetIds": [str(uuid7())]},
            headers={"Authorization": f"Bearer {bad}"},
        )
        assert res.status_code == 401


async def test_keyword_search_works_for_non_ascii_text(db, platform, tenant):
    dataset = str(uuid7())
    doc, _ = await index_document(
        db,
        platform,
        tenant,
        dataset,
        "Café",
        "text/plain",
        "Le café ouvre à huit heures. Руководство по отпуску: двадцать пять дней.".encode(),
    )
    from eurus_ai.modules.retrieval import retrieve

    for query in ("café", "двадцать"):
        assert any(c.document_id == doc for c in await retrieve(tenant.ctx, query, [dataset])), query
