"""The shared outbound HTTP client (D-5o) and keeping slow work off the event loop (R5)."""

import asyncio
import time

import httpx
import pytest

from eurus_ai.chassis.blocking import Blocking, ProcessPoolDisabled
from eurus_ai.chassis.http import DEADLINE_HEADER, DeadlineExceeded, HttpClient, set_deadline_from_header
from eurus_ai.chassis.settings import HttpSettings


class Script:
    """A fake server that answers from a list, and records what it was sent."""

    def __init__(self, *answers) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def client(script: Script, retries: int = 2) -> HttpClient:
    return HttpClient(
        HttpSettings(connect_timeout_ms=1000, timeout_ms=5000, retries=retries), httpx.MockTransport(script)
    )


async def test_safe_calls_are_retried_on_connection_errors_and_5xx():
    s = Script(httpx.ConnectError("refused"), httpx.Response(503), httpx.Response(200))
    res = await client(s).get("http://svc/x")
    assert res.status_code == 200 and len(s.requests) == 3


async def test_retries_stop_at_the_limit():
    s = Script(httpx.Response(502), httpx.Response(502), httpx.Response(502), httpx.Response(200))
    res = await client(s).get("http://svc/x")
    assert res.status_code == 502 and len(s.requests) == 3


async def test_a_post_is_retried_only_with_an_idempotency_key():
    s = Script(httpx.Response(503))
    assert (await client(s).post("http://svc/x")).status_code == 503 and len(s.requests) == 1
    s = Script(httpx.Response(503), httpx.Response(201))
    res = await client(s).post("http://svc/x", idempotency_key="k-1")
    assert res.status_code == 201 and s.requests[1].headers["idempotency-key"] == "k-1"


async def test_429_is_retried_only_when_retry_after_is_short():
    s = Script(httpx.Response(429, headers={"retry-after": "30"}))
    assert (await client(s).get("http://svc/x")).status_code == 429 and len(s.requests) == 1
    s = Script(httpx.Response(429, headers={"retry-after": "0"}), httpx.Response(200))
    assert (await client(s).get("http://svc/x")).status_code == 200


async def test_a_400_is_never_retried():
    s = Script(httpx.Response(400))
    assert (await client(s).get("http://svc/x")).status_code == 400 and len(s.requests) == 1


async def test_an_incoming_deadline_is_passed_on_and_bounds_the_call():
    async def scenario():
        set_deadline_from_header(str(int((time.time() + 10) * 1000)))
        s = Script(httpx.Response(200))
        await client(s).get("http://svc/x")
        assert DEADLINE_HEADER in s.requests[0].headers
        set_deadline_from_header(str(int((time.time() - 1) * 1000)))
        with pytest.raises(DeadlineExceeded):
            await client(Script()).get("http://svc/x")

    # A task of its own, so the deadline does not leak into other tests.
    await asyncio.ensure_future(scenario())


def _cpu_square(n: int) -> int:
    return n * n


async def test_a_slow_blocking_call_on_the_thread_pool_does_not_freeze_the_loop(client):
    blocking = Blocking(threads_max=2)
    try:
        slow = asyncio.ensure_future(blocking.run_io(time.sleep, 0.5, timeout_s=5))
        started = time.monotonic()
        res = await client_get(client, "/healthz/live")
        assert res.status_code == 200 and time.monotonic() - started < 0.3, "the loop answered while the thread slept"
        await slow
        with pytest.raises(TimeoutError):
            await blocking.run_io(time.sleep, 1, timeout_s=0.1)
    finally:
        blocking.close()


async def client_get(c, path):
    return await c.get(path)


async def test_cpu_work_runs_in_a_process_pool_only_where_one_exists():
    with_pool = Blocking(threads_max=1, processes_max=1)
    without = Blocking(threads_max=1)
    try:
        assert await with_pool.run_cpu(_cpu_square, 12, timeout_s=30) == 144
        with pytest.raises(ProcessPoolDisabled):
            await without.run_cpu(_cpu_square, 2, timeout_s=1)
    finally:
        with_pool.close()
        without.close()


async def test_a_huge_or_malformed_deadline_header_is_ignored_and_never_crashes_a_request(client):
    for value in ("1" + "0" * 400, "abc", "-5", "1e9", ""):
        res = await client.get("/api/v1/no-such-route", headers={"x-eurus-deadline": value})
        assert res.status_code == 404 and res.headers["content-type"].startswith("application/problem+json"), value
        assert res.json()["requestId"] == res.headers["x-request-id"]
