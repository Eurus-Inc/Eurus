"""The shared conformance cases in contracts/conformance/ (decision 0015, D-5g), run against the AI plane.

The control plane runs the same files (apps/control/src/conformance.test.ts). A security or wire rule is written there
once, as data, so the two implementations cannot quietly drift apart. This file only interprets the cases.
"""

import base64
import hashlib
import hmac
import json
import re
import socket
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.outbox import Consumer, PermanentError

from .conftest import ISSUER, REPO, running_app, settings_for

CASES = REPO / "contracts/conformance"
TENANT_ROUTE = "/api/v1/ai/context"
PLATFORM_ROUTE = "/healthz/ready/details"
UUID7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def load(name: str) -> dict:
    return json.loads((CASES / name).read_text())


TOKENS = load("tokens.json")
OUTBOX = load("outbox.json")


def _b64(v: object) -> str:
    raw = v if isinstance(v, bytes) else json.dumps(v, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _time(v: object) -> object:
    if isinstance(v, str) and v.startswith("now"):
        return int(time.time()) + (0 if v == "now" else int(v[3:]))
    return v


def mint(signer, claims: dict, sign: str | None) -> str:
    payload = {k: _time(v) for k, v in claims.items() if v is not None}
    if sign == "none":
        return f"{_b64({'alg': 'none', 'typ': 'JWT'})}.{_b64(payload)}."
    if sign == "hs256":
        # The classic confusion attack: the "secret" is the server's public key text. Built by hand, because PyJWT
        # (rightly) refuses to use a PEM key as an HMAC secret.
        head = f"{_b64({'alg': 'HS256', 'typ': 'JWT'})}.{_b64(payload)}"
        mac = hmac.new(signer.public_pem.encode(), head.encode(), hashlib.sha256).digest()
        return f"{head}.{_b64(mac)}"
    key = ec.generate_private_key(ec.SECP256R1()) if sign == "other_key" else signer.private_key
    return jwt.encode(payload, key, algorithm="ES256")


def dead_url() -> str:
    """A key-list URL on a port nothing listens on: the provider is down from the start."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/jwks"


@pytest.fixture(scope="module")
async def outage(admin):
    async with running_app(settings_for(None, EURUS_PLATFORM_OIDC_JWKS_URL=dead_url())) as c:
        yield c


# ---------------------------------------------------------------------------------------------------- tokens.json


@pytest.mark.parametrize("case", TOKENS["cases"], ids=[c["name"] for c in TOKENS["cases"]])
async def test_tokens(case, client, outage, tenants, signer, admin):
    app = outage if case.get("keys") == "unavailable" else client
    org_key, org_id = await tenants.create("disabled" if case.get("org") == "disabled" else "active")
    if case.get("org") == "missing":
        org_key = "zz" + uuid7().replace("-", "")[-10:]
    if case.get("org") in ("missing", "other_id"):
        org_id = uuid7()
    fill = {
        "$issuer": ISSUER,
        "$user": uuid7(),
        "$orgKey": org_key,
        "$orgId": org_id,
        "$nowText": str(int(time.time())),
        "$orgIdNewline": f"{org_id}\n",
    }
    claims = {
        k: fill.get(v, v) if isinstance(v, str) else v
        for k, v in {**TOKENS["base"]["claims"], **case.get("claims", {})}.items()
    }

    headers = {}
    if "authorization" not in case:
        headers["authorization"] = f"Bearer {mint(signer, claims, case.get('sign'))}"
    elif case["authorization"] is not None:
        headers["authorization"] = case["authorization"]
    route = PLATFORM_ROUTE if case.get("route") == "platform" else TENANT_ROUTE
    res = await app.get(route, headers=headers)

    expect = case["expect"]
    assert res.status_code == expect["status"], res.text
    if "code" in expect:
        assert res.json()["code"] == expect["code"]
    if expect.get("retryAfter"):
        assert int(res.headers["retry-after"]) > 0


# ---------------------------------------------------------------------------------------------------- request-id.json


@pytest.mark.parametrize("case", load("request-id.json")["cases"], ids=lambda c: c["name"])
async def test_request_id(case, client):
    headers = {} if case["header"] is None else {"x-request-id": case["header"].encode()}
    res = await client.get("/api/v1/no-such-route", headers=headers)
    rid = res.headers["x-request-id"]
    if case["kept"]:
        assert rid == case["header"]
    else:
        assert UUID7.match(rid), rid
    assert res.json()["requestId"] == rid


# ---------------------------------------------------------------------------------------------------- problem.json


@pytest.mark.parametrize("case", load("problem.json")["cases"], ids=lambda c: c["name"])
async def test_problem(case, client, outage, signer):
    def fill(v: str) -> str:
        return v.replace("$tenantRoute", TENANT_ROUTE)

    req = case["request"]
    app = outage if req.get("keys") == "unavailable" else client
    headers = {}
    if req.get("keys") == "unavailable":
        claims = {**TOKENS["base"]["claims"], "iss": ISSUER, "sub": "u", "eurus.tid": "acme", "eurus.oid": uuid7()}
        headers["authorization"] = f"Bearer {mint(signer, claims, None)}"
    res = await app.request(req["method"], fill(req["path"]), headers=headers)
    e = case["expect"]
    body = res.json()
    assert res.status_code == e["status"]
    assert res.headers["content-type"].startswith(e["contentType"])
    for k in ("type", "code", "title"):
        assert body[k] == e[k], k
    assert body["status"] == e["status"]
    assert body["instance"] == fill(e["instance"])
    assert set(e["members"]) <= set(body), "every required member is present"
    assert set(body) <= set(e["members"]) | set(e["optional"]), "no other member is present"
    if e.get("retryAfterHeader"):
        assert int(res.headers["retry-after"]) > 0


# ---------------------------------------------------------------------------------------------------- outbox.json

OUTBOX_RUNS = [(c, path) for c in OUTBOX["cases"] for path in c["paths"]]


@pytest.mark.parametrize("case,path", OUTBOX_RUNS, ids=[f"{p}: {c['name']}" for c, p in OUTBOX_RUNS])
async def test_outbox(case, path, client, tenants, admin):
    chassis = client.app.state.chassis
    outbox = chassis.outbox
    await admin.execute(
        "CREATE TABLE IF NOT EXISTS public.conformance_effects (event_id uuid NOT NULL, worker text NOT NULL)"
    )
    a_key, _ = await tenants.create()
    b_key, _ = await tenants.create()
    # The AI tables of a new tenant are made on first use (D-5f); make them now, so the short path runs at once.
    assert await chassis.migrator.ensure_ready(a_key) and await chassis.migrator.ensure_ready(b_key)

    def fill(v: str) -> str:
        return v.replace("$otherOrgKey", b_key).replace("$orgKey", a_key)

    suffix = uuid7().replace("-", "")[-12:]
    event_type = f"eurus.conformance.{suffix}.v1"
    state = {"behaviour": "ok", "calls": 0, "event_id": ""}

    async def effect(conn, worker: str) -> None:
        await conn.execute(
            "INSERT INTO public.conformance_effects (event_id, worker) VALUES (%s, %s)", (state["event_id"], worker)
        )
        if state["behaviour"] == "fail":
            raise RuntimeError("transient failure")
        if state["behaviour"] == "permanent":
            raise PermanentError("can never succeed")

    async def handler(event, ctx, conn):
        state["calls"] += 1
        await effect(conn, "short")

    async def compute(event, ctx, lease):
        state["calls"] += 1
        return {"ok": True}

    async def apply(event, ctx, result, conn):
        await effect(conn, "lease")

    name = f"conformance-{path}-{suffix}"
    if path == "short":
        consumer = Consumer.short(name, [event_type], handler)
    else:
        consumer = Consumer.lease(name, [event_type], compute, apply)
    claims: dict = {}

    async def delivery() -> dict:
        cur = await admin.execute(
            """SELECT state, attempts, last_error, claim_token, claimed_by,
                      EXTRACT(EPOCH FROM available_at - now())::float AS due_in
                 FROM platform.outbox_deliveries WHERE consumer = %s AND event_id = %s""",
            (name, state["event_id"]),
        )
        row = await cur.fetchone()
        return dict(zip([d.name for d in cur.description], row, strict=True))

    async def ready() -> None:
        await outbox.register(consumer)
        await outbox.enrol(consumer)

    try:
        for s in case["steps"]:
            do = s["do"]
            if do == "insert_event":
                state["event_id"] = uuid7()
                await admin.execute(
                    "INSERT INTO platform.outbox (id, org_key, type, subject, data) VALUES (%s, %s, %s, %s, '{}')",
                    (state["event_id"], fill(s["orgKey"]), event_type, fill(s["subject"])),
                )
            elif do == "run":
                state["behaviour"] = s["handler"]
                await ready()
                await outbox.run_once(consumer)
            elif do == "make_due" or do == "expire_lease":
                await admin.execute(
                    "UPDATE platform.outbox_deliveries SET available_at = now() WHERE consumer = %s AND event_id = %s",
                    (name, state["event_id"]),
                )
            elif do == "lease_externally":
                await outbox.register(consumer)
                await admin.execute(
                    """INSERT INTO platform.outbox_deliveries
                         (consumer, event_id, available_at, claim_token, claimed_by, claimed_at, attempts)
                       VALUES (%s, %s, now() + interval '60 seconds', gen_random_uuid(), 'another-worker', now(), 1)""",
                    (name, state["event_id"]),
                )
            elif do == "park_by_operator":
                await admin.execute(
                    "UPDATE platform.outbox_deliveries SET state = 'parked' WHERE consumer = %s AND event_id = %s",
                    (name, state["event_id"]),
                )
            elif do == "claim":
                await ready()
                got = await outbox.claim(consumer, s["worker"])
                outcome = "none" if got is None else "parked" if got == "parked" else "claimed"
                assert outcome == s["expect"], f"claim by {s['worker']}"
                if outcome == "claimed":
                    claims[s["worker"]] = got
            elif do == "heartbeat":
                ok = await outbox.heartbeat(consumer, claims[s["worker"]])
                assert ("ok" if ok else "lost") == s["expect"], f"heartbeat by {s['worker']}"
            elif do == "apply":
                state["behaviour"] = "ok"
                c = claims[s["worker"]]
                ctx = await outbox._tenant(c.event, name)  # the same lookup run_lease does
                applied = await outbox.apply(consumer, c, ctx, lambda conn, w=s["worker"]: effect(conn, w))
                assert ("committed" if applied else "discarded") == s["expect"], f"apply by {s['worker']}"
            elif do == "fail":
                await outbox.fail(consumer, claims[s["worker"]], RuntimeError("transient failure"))
            elif do == "expect":
                d = await delivery()
                effects = (
                    await (
                        await admin.execute(
                            "SELECT count(*) AS n FROM public.conformance_effects WHERE event_id = %s",
                            (state["event_id"],),
                        )
                    ).fetchone()
                )[0]

                def num(v):
                    return v[path] if isinstance(v, dict) else v

                if "state" in s:
                    assert d["state"] == s["state"], "state"
                if "attempts" in s:
                    assert d["attempts"] == num(s["attempts"]), "attempts"
                if "effects" in s:
                    assert effects == s["effects"], "committed effects"
                if "handlerCalls" in s:
                    assert state["calls"] == s["handlerCalls"], "handler calls"
                if "lastError" in s and s["lastError"] is None:
                    assert d["last_error"] is None, "last error cleared"
                if "lastErrorStartsWith" in s:
                    assert d["last_error"] is not None and d["last_error"].startswith(s["lastErrorStartsWith"]), d[
                        "last_error"
                    ]
                if "lastErrorContains" in s:
                    assert d["last_error"] is not None and s["lastErrorContains"] in d["last_error"], d["last_error"]
                if "claimToken" in s and s["claimToken"] is None:
                    assert d["claim_token"] is None, "claim token"
                if "claimedBy" in s:
                    assert d["claimed_by"] == s["claimedBy"], "claimed by"
                for key in ("backoffSeconds", "leaseSeconds"):
                    if key in s:
                        assert s[key] - 2 <= d["due_in"] <= s[key] + 1, f"{key}: {d['due_in']}"
            else:
                raise AssertionError(f"unknown step {do}")
    finally:
        await admin.execute("DELETE FROM public.conformance_effects WHERE event_id = %s", (state["event_id"] or None,))
        await admin.execute("DELETE FROM platform.outbox_deliveries WHERE consumer = %s", (name,))
        await admin.execute("DELETE FROM platform.outbox_consumers WHERE name = %s", (name,))
        await admin.execute("DELETE FROM platform.outbox WHERE type = %s", (event_type,))
