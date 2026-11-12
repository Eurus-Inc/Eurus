import pytest
from fastapi.testclient import TestClient

from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.main import create_app

client = TestClient(create_app())


def test_liveness_answers():
    res = client.get("/healthz/live")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_readiness_lists_all_nine_ai_modules():
    res = client.get("/healthz/ready")
    assert res.status_code == 200
    assert [m["name"] for m in res.json()["modules"]] == [
        "gateway",
        "ingestion",
        "retrieval",
        "orchestrator",
        "guardrails",
        "evaluation",
        "knowledge",
        "agentruntime",
        "connectorhub",
    ]


def test_unknown_routes_return_problem_json():
    res = client.get("/api/v1/nope")
    assert res.status_code == 404
    assert res.headers["content-type"].startswith("application/problem+json")
    assert res.json()["code"] == "EUR-API-0404"


def test_tenant_context_names_and_validation():
    ctx = TenantContext(org_key="acme", org_id="o1", user_id="u1")
    assert ctx.postgres_schema == "t_acme"
    assert ctx.object_prefix == "t-acme"
    assert ctx.redis_prefix == "eurus:acme:"
    with pytest.raises(ValueError):
        TenantContext(org_key="Bad Key", org_id="o1", user_id="u1")
