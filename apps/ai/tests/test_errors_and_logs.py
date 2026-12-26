"""Error bodies, the error registry, scrubbing of stored text, ids and JSON logs."""

import io
import json
import logging
import re

from eurus_ai.chassis.errors import GENERIC_CODES, RESERVED_MEMBERS, UNEXPECTED_CODE, problem_body, scrub
from eurus_ai.chassis.ids import is_uuid, uuid7
from eurus_ai.chassis.logging import JsonFormatter, LogSource, set_request_context, start_request_context

from .conftest import REPO

REGISTRY = json.loads((REPO / "contracts/errors.json").read_text())


def test_generic_codes_are_the_registrys_and_the_control_planes():
    from_registry = {c for c in REGISTRY if c.startswith("EUR-API-")}
    assert set(GENERIC_CODES.values()) | {UNEXPECTED_CODE} == from_registry
    for status, code in GENERIC_CODES.items():
        assert code == f"EUR-API-0{status}"
    # The control plane's table, read from its source, must be the same one.
    ts = (REPO / "apps/control/src/chassis/problem.filter.ts").read_text()
    control = dict(re.findall(r"^\s+(\d{3}): '(EUR-API-\d{4})',$", ts, re.MULTILINE))
    assert {int(k): v for k, v in control.items()} == GENERIC_CODES


def test_every_code_used_in_the_ai_source_is_registered():
    used = set()
    for f in (REPO / "apps/ai/eurus_ai").rglob("*.py"):
        used |= set(re.findall(r"[\"'](EUR-[A-Z]+-\d{4})[\"']", f.read_text()))
    assert "EUR-ORG-0403" in used
    assert used - set(REGISTRY) == set()


def test_an_extension_can_never_replace_a_standard_member():
    body = problem_body(
        status=409,
        code="EUR-API-0409",
        detail="busy",
        instance="/x",
        request_id="r-1",
        extensions={"status": 200, "code": "x", "blockingTurnId": "t1"},
    )
    assert body["status"] == 409 and body["code"] == "EUR-API-0409" and body["blockingTurnId"] == "t1"
    assert body["type"] == "urn:eurus:error:EUR-API-0409"
    assert "status" in RESERVED_MEMBERS


def test_stored_error_text_is_scrubbed_and_capped():
    blob = "QUJD" * 60
    text = scrub(f"parse failed on {blob} via postgresql://eurus:s3cret@db:5432/eurus and more")
    assert blob not in text and "[base64 removed]" in text
    assert "s3cret" not in text and "postgresql://***@db:5432" in text
    assert len(scrub("word " * 1000)) == 2000


def test_uuid7_sorts_by_time_and_has_version_7():
    a, b = uuid7(1_700_000_000_000), uuid7(1_700_000_000_001)
    assert a < b and is_uuid(a) and a[14] == "7"
    assert not is_uuid("nope") and not is_uuid(None)


def test_log_lines_use_the_mbd_field_names_and_only_allowed_fields():
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(JsonFormatter(LogSource("eurus-ai", "1.2.3", "dev", "local")))
    log = logging.getLogger("test.fields")
    log.handlers[:] = [handler]
    log.propagate = False
    log.setLevel(logging.INFO)
    start_request_context("req-00000001")
    set_request_context(tenant="acme", user_id="u1")
    log.warning("token %s", "QUJD" * 40, extra={"fields": {"method": "GET", "status": 200, "password": "x"}})
    line = json.loads(out.getvalue())
    for k in ("timestamp", "level", "service", "version", "env", "region", "scope", "msg"):
        assert k in line, k
    assert line["level"] == "warn" and line["service"] == "eurus-ai" and line["version"] == "1.2.3"
    assert line["request_id"] == "req-00000001" and line["tenant"] == "acme" and line["user_id"] == "u1"
    assert line["method"] == "GET" and line["status"] == 200 and "password" not in line
    assert "[base64 removed]" in line["msg"], "messages are scrubbed too"
    start_request_context("req-00000002")
    log.info("next")
    second = json.loads(out.getvalue().splitlines()[1])
    assert "tenant" not in second and "user_id" not in second, "a new request starts without the old tenant"


def test_only_connection_failures_and_lock_waits_map_to_503_like_the_control_plane():
    import psycopg
    import psycopg.errors

    from eurus_ai.chassis.errors import as_problem

    assert as_problem(psycopg.OperationalError("connection refused")).status == 503
    assert as_problem(psycopg.errors.LockNotAvailable("lock timeout")).status == 503
    assert as_problem(psycopg.errors.QueryCanceled("statement timeout")) is None, "stays an unexpected 500"
    assert as_problem(psycopg.errors.DeadlockDetected("deadlock")) is None
