"""The orchestrator's entry points on the real app and database (decision 0020).

HTTP: the chat route (stream and JSON result), reconnect, Stop, the busy rule, limits and refusals. In process:
run_turn for evaluation. Messaging: the hub with the loopback adapter, the delivery ledger in PostgreSQL, retries,
give-ups and the recovery after a restart. The answer pipeline is not built, so tests install a scripted runner where
they need an answer; the placeholder runner is tested as it ships.
"""

import asyncio
import dataclasses
import json
from datetime import UTC, datetime

import pytest

from eurus_ai.chassis.errors import Problem
from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules import orchestrator
from eurus_ai.modules.orchestrator import errors, front_door, runtime
from eurus_ai.modules.orchestrator.channels import delivery, ledger
from eurus_ai.modules.orchestrator.channels import hub as hub_module
from eurus_ai.modules.orchestrator.runner import PlaceholderRunner, started_payload
from eurus_ai.modules.orchestrator.settings import OrchestratorSettings
from eurus_ai.modules.orchestrator.turns import DELTA, TURN_STARTED

from .conftest import bearer

SEND = orchestrator.SendResult


class ScriptRunner:
    """Answers with fixed deltas. `gate`: waits for it after `turn.started`, so a test can act while turns run."""

    def __init__(
        self,
        deltas=("Twenty ", "days."),
        gate: asyncio.Event | None = None,
        fail: Exception | None = None,
        end: bool = True,
    ):
        self.deltas, self.gate, self.fail, self.end = deltas, gate, fail, end
        self.questions: list[str] = []

    async def run(self, turn):
        self.questions.append(turn.request.text)
        turn.emit(TURN_STARTED, started_payload(turn))
        if self.gate is not None:
            await self.gate.wait()
        for d in self.deltas:
            turn.emit(DELTA, {"text": d})
        if self.fail is not None:
            raise self.fail
        if self.end:
            turn.complete(answer_status="answered", finish_reason="stop")


def events_of(body: str) -> list[tuple[str, str, dict]]:
    """(id, event, data) of every event in an SSE body."""
    out = []
    for block in body.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.split("\n") if ": " in line and not line.startswith(":"))
        if "event" in fields:
            out.append((fields["id"], fields["event"], json.loads(fields["data"])))
    return out


@pytest.fixture
async def rt(client):
    chassis = client.app.state.chassis
    r = runtime.configure(OrchestratorSettings(sse_heartbeat_s=5, delivery_retry_base_s=0.01))
    r.chassis = chassis
    yield r
    for t in r.registry.live_turns():
        if t.task is not None:
            t.task.cancel()
    await asyncio.sleep(0)
    runtime.configure().chassis = chassis


@pytest.fixture
async def org(tenants, client):
    org_key, org_id = await tenants.create()
    assert await client.app.state.chassis.migrator.ensure_ready(org_key)
    return org_key, org_id


def _token(signer, org, roles=("User",), channel: str | None = "web", sub: str | None = None) -> dict:
    extra = {"eurus.ctx": channel} if channel is not None else {}
    if sub:
        extra["sub"] = sub
    return bearer(signer.tenant_token(org[0], org[1], list(roles), **extra))


async def _ask(
    client,
    headers,
    conversation=None,
    *,
    text="How many days of leave?",
    accept="text/event-stream",
    key=None,
    body=None,
):
    """One question. Bounded, so a regression that leaves a turn open fails the test instead of hanging the run."""
    request = client.post(
        f"/api/v1/chat/conversations/{conversation or uuid7()}/turns",
        json=body if body is not None else {"input": {"text": text}},
        headers={**headers, "accept": accept, "idempotency-key": key or uuid7()},
    )
    return await asyncio.wait_for(request, 10)


async def _until(predicate, timeout=3.0):
    async def wait():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(wait(), timeout)


# ------------------------------------------------------------------------------------------- HTTP: as it ships


async def test_the_placeholder_streams_a_start_then_an_honest_error(client, signer, org, rt):
    assert isinstance(rt.runner, PlaceholderRunner)
    conversation = uuid7()
    r = await _ask(client, _token(signer, org), conversation)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-store" and r.headers["x-accel-buffering"] == "no"
    turn_id = r.headers["x-eurus-turn-id"]
    assert r.text.startswith("retry: 3000\n\n")
    events = events_of(r.text)
    assert [e[1] for e in events] == ["turn.started", "error"]
    assert [e[0] for e in events] == [f"{turn_id}:1", f"{turn_id}:2"]
    started, error = events[0][2], events[1][2]
    assert started["turnId"] == turn_id and started["conversationId"] == conversation and started["surface"] == "web"
    assert error["code"] == errors.NOT_BUILT and error["status"] == 503 and error["retryable"] is False


async def test_an_api_caller_asking_for_json_gets_the_problem_as_the_reply(client, signer, org, rt):
    r = await _ask(client, _token(signer, org, channel=None), accept="application/json")
    assert r.status_code == 503
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["code"] == errors.NOT_BUILT


# ------------------------------------------------------------------------------------------- HTTP: with an answer


async def test_a_streamed_answer_ends_with_turn_completed(client, signer, org, rt):
    rt.runner = ScriptRunner()
    r = await _ask(client, _token(signer, org), text="  How many days?  ")
    names = [e[1] for e in events_of(r.text)]
    assert names == ["turn.started", "delta", "delta", "turn.completed"]
    done = events_of(r.text)[-1][2]
    assert (done["answerStatus"], done["finishReason"]) == ("answered", "stop")
    assert rt.runner.questions == ["How many days?"]  # cleaned before the runner sees it


async def test_an_api_caller_can_take_the_whole_result_as_json(client, signer, org, rt):
    rt.runner = ScriptRunner()
    r = await _ask(client, _token(signer, org, channel="api"), accept="application/json")
    assert r.status_code == 200
    body = r.json()
    assert body == {
        "turnId": r.headers["x-eurus-turn-id"],
        "surface": "api",
        "status": "completed",
        "answerStatus": "answered",
        "finishReason": "stop",
        "text": "Twenty days.",
        "citations": [],
    }
    # Both acceptable: the stream wins.
    both = await _ask(client, _token(signer, org, channel="api"), accept="application/json, text/event-stream")
    assert both.headers["content-type"].startswith("text/event-stream")


# ------------------------------------------------------------------------------------------- HTTP: refusals


@pytest.mark.parametrize(
    ("channel", "accept", "status", "code"),
    [
        ("web", "application/json", 415, "EUR-API-0415"),  # the web app streams only
        ("api", "text/html", 415, "EUR-API-0415"),
        ("teams", "text/event-stream", 403, errors.SURFACE_REFUSED),  # Teams has its own entry point
        ("widget", "text/event-stream", 403, errors.SURFACE_REFUSED),  # listed, but not built yet (step 24)
        ("bogus", "text/event-stream", 403, errors.SURFACE_REFUSED),
    ],
)
async def test_the_surface_and_delivery_are_checked_before_anything_runs(
    client, signer, org, rt, channel, accept, status, code
):
    rt.runner = ScriptRunner()
    r = await _ask(client, _token(signer, org, channel=channel), accept=accept)
    assert (r.status_code, r.json()["code"]) == (status, code)
    assert rt.runner.questions == []


@pytest.mark.parametrize(
    ("body", "headers", "code"),
    [
        ({"input": {"text": "  "}}, {}, errors.QUESTION_EMPTY),
        ({"input": {"text": "x" * 32_001}}, {}, errors.QUESTION_TOO_LONG),
        ({"input": {"text": "q"}, "options": {"stream": False}}, {}, "EUR-API-0400"),  # options not built are refused
        ({"input": {"text": "q"}, "client": {"channel": "widget"}}, {}, "EUR-API-0400"),  # the body cannot pick it
        ({"input": {"text": 3}}, {}, "EUR-API-0400"),
        ({"input": {"text": "q"}}, {"idempotency-key": "not-a-uuid"}, "EUR-API-0400"),
        (
            {"input": {"text": "q"}, "client": {"clientTurnId": "0193a1c2-9cff-7000-8000-00000000aaaa"}},
            {},
            "EUR-API-0400",
        ),
    ],
)
async def test_the_request_is_checked_with_the_mbd_codes(client, signer, org, rt, body, headers, code):
    rt.runner = ScriptRunner()
    r = await client.post(
        f"/api/v1/chat/conversations/{uuid7()}/turns",
        json=body,
        headers={**_token(signer, org), "accept": "text/event-stream", "idempotency-key": uuid7(), **headers},
    )
    assert r.json()["code"] == code, r.text
    assert rt.runner.questions == []


async def test_a_missing_idempotency_key_is_refused(client, signer, org, rt):
    r = await client.post(
        f"/api/v1/chat/conversations/{uuid7()}/turns",
        json={"input": {"text": "q"}},
        headers={**_token(signer, org), "accept": "text/event-stream"},
    )
    assert (r.status_code, r.json()["code"]) == (400, "EUR-API-0400")


async def test_an_auditor_cannot_ask(client, signer, org, rt):
    r = await _ask(client, _token(signer, org, roles=("Auditor",)))
    assert (r.status_code, r.json()["code"]) == (403, "EUR-API-0403")


async def test_a_body_channel_that_matches_the_token_is_accepted(client, signer, org, rt):
    rt.runner = ScriptRunner()
    key = uuid7()
    r = await _ask(
        client,
        _token(signer, org),
        key=key,
        body={
            "input": {"text": "q"},
            "client": {"channel": "web", "clientTurnId": key, "timezone": "Europe/London"},
            "options": {"locale": "en-GB"},
        },
    )
    assert r.status_code == 200 and events_of(r.text)[-1][1] == "turn.completed"


# ------------------------------------------------------------------------------------------- HTTP: busy, retries, caps


async def test_one_answer_at_a_time_per_conversation_and_a_retry_joins_it(client, signer, org, rt):
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    headers, conversation, key = _token(signer, org, sub="alice"), uuid7(), uuid7()
    first = asyncio.create_task(_ask(client, headers, conversation, key=key))
    await _until(lambda: rt.registry.live_count() == 1)
    running = rt.registry.live_turns()[0]

    busy = await _ask(client, headers, conversation)
    assert (busy.status_code, busy.json()["code"]) == (409, errors.BUSY)
    assert busy.json()["activeTurnId"] == running.turn_id

    # The same key again (a network retry) joins the running turn instead of starting a second one.
    retry = asyncio.create_task(_ask(client, headers, conversation, key=key))
    await _until(lambda: running.readers == 2)
    # The same key with another question is a client bug.
    clash = await _ask(client, headers, conversation, key=key, text="Something else?")
    assert (clash.status_code, clash.json()["code"]) == (422, "EUR-API-0422")
    elsewhere = await _ask(client, headers, uuid7(), key=key)  # the same key in another conversation
    assert (elsewhere.status_code, elsewhere.json()["code"]) == (422, "EUR-API-0422")

    gate.set()
    a, b = await first, await retry
    assert a.headers["x-eurus-turn-id"] == b.headers["x-eurus-turn-id"] == running.turn_id
    assert a.text == b.text and rt.runner.questions == ["How many days of leave?"]

    # Once it has ended, the conversation takes the next question.
    after = await _ask(client, headers, conversation)
    assert events_of(after.text)[-1][1] == "turn.completed"


async def test_one_person_has_at_most_three_answers_running(client, signer, org, rt):
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    headers = _token(signer, org, sub="bob")
    tasks = [asyncio.create_task(_ask(client, headers)) for _ in range(3)]
    await _until(lambda: rt.registry.live_count() == 3)
    fourth = await _ask(client, headers)
    assert (fourth.status_code, fourth.json()["code"]) == (429, errors.USER_LIMIT)
    assert fourth.headers["retry-after"] == "5"
    other = asyncio.create_task(_ask(client, _token(signer, org, sub="carol")))  # someone else is not affected
    await _until(lambda: rt.registry.live_count() == 4)
    gate.set()
    for t in [*tasks, other]:
        assert (await t).status_code == 200
    assert rt.registry.live_count() == 0


async def test_the_process_bulkhead_answers_503(client, signer, org, rt):
    rt.registry.settings = dataclasses.replace(rt.settings, max_concurrent_turns=1)
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    first = asyncio.create_task(_ask(client, _token(signer, org, sub="dan")))
    await _until(lambda: rt.registry.live_count() == 1)
    r = await _ask(client, _token(signer, org, sub="erin"))
    assert (r.status_code, r.json()["code"], r.headers["retry-after"]) == (503, "EUR-API-0503", "2")
    gate.set()
    await first


async def test_a_shutting_down_server_takes_no_new_turns(client, signer, org, rt):
    class Draining:
        draining = True

    rt.chassis = dataclasses.replace(client.app.state.chassis, lifecycle=Draining())
    r = await _ask(client, _token(signer, org))
    assert (r.status_code, r.json()["code"]) == (503, "EUR-API-0503")


# ------------------------------------------------------------------------------------------- HTTP: reconnect and Stop


async def test_a_client_reconnects_from_where_it_stopped(client, signer, org, rt):
    rt.runner = ScriptRunner(deltas=("a", "b", "c"))
    headers = _token(signer, org, sub="fay")
    r = await _ask(client, headers)
    turn_id = r.headers["x-eurus-turn-id"]
    again = await client.get(
        f"/api/v1/chat/turns/{turn_id}/events", headers={**headers, "last-event-id": f"{turn_id}:3"}
    )
    assert again.status_code == 200
    assert [(e[0], e[1]) for e in events_of(again.text)] == [
        (f"{turn_id}:4", "delta"),
        (f"{turn_id}:5", "turn.completed"),
    ]
    whole = await client.get(f"/api/v1/chat/turns/{turn_id}/events", headers=headers)
    assert len(events_of(whole.text)) == 5

    # Someone else, or an unknown turn: 404, as if it did not exist.
    nope = await client.get(f"/api/v1/chat/turns/{turn_id}/events", headers=_token(signer, org, sub="gus"))
    assert (nope.status_code, nope.json()["code"]) == (404, errors.NOT_FOUND)
    unknown = await client.get(f"/api/v1/chat/turns/{uuid7()}/events", headers=headers)
    assert unknown.status_code == 404


async def test_stop_ends_a_running_answer_as_cancelled(client, signer, org, rt):
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    headers = _token(signer, org, sub="hal")
    asked = asyncio.create_task(_ask(client, headers))
    await _until(lambda: rt.registry.live_count() == 1)
    turn = rt.registry.live_turns()[0]

    stranger = await client.post(f"/api/v1/chat/turns/{turn.turn_id}:cancel", headers=_token(signer, org, sub="ivy"))
    assert stranger.status_code == 404

    r = await client.post(f"/api/v1/chat/turns/{turn.turn_id}:cancel", headers=headers)
    assert r.status_code == 202 and r.json() == {"turnId": turn.turn_id, "status": "cancelling"}
    events = events_of((await asked).text)
    assert [e[1] for e in events] == ["turn.started", "turn.completed"]
    assert events[-1][2]["finishReason"] == "cancelled"
    # Stop after the end changes nothing and says how it ended.
    late = await client.post(f"/api/v1/chat/turns/{turn.turn_id}:cancel", headers=headers)
    assert late.json() == {"turnId": turn.turn_id, "status": "cancelled"}
    assert rt.registry.live_count() == 0


# ------------------------------------------------------------------------------------------- the front door itself


def _caller(org, user="u1", roles=("User",)):
    return orchestrator.Caller(TenantContext(org[0], org[1], user, roles), user, roles)


async def test_evaluation_runs_a_turn_in_process(org, rt):
    rt.runner = ScriptRunner()
    evaluator = orchestrator.Caller(TenantContext.for_job(org[0], org[1], "eval"), "system:eval", ())
    result = await orchestrator.run_turn(
        evaluator,
        orchestrator.TurnRequest(surface=orchestrator.Surface.EVAL, text="How many days?", session_key=None),
    )
    assert (result.status, result.surface, result.text) == ("completed", "eval", "Twenty days.")


async def test_a_surface_that_is_not_built_is_refused_in_process(org, rt):
    with pytest.raises(Problem) as refused:
        await orchestrator.run_turn(
            _caller(org), orchestrator.TurnRequest(surface=orchestrator.Surface.WORKFLOW, text="q", session_key=None)
        )
    assert refused.value.code == errors.SURFACE_REFUSED and "step 26" in refused.value.detail


@pytest.mark.parametrize(
    ("runner", "code"),
    [
        (ScriptRunner(fail=RuntimeError("bug")), "EUR-API-0500"),  # a crash still ends the turn
        (ScriptRunner(end=False), "EUR-API-0500"),  # a runner that forgets to end it
        (ScriptRunner(fail=errors.not_built()), errors.NOT_BUILT),  # a Problem keeps its code
    ],
)
async def test_every_turn_ends_with_exactly_one_terminal_event(org, rt, runner, code):
    rt.runner = runner
    turn = await front_door.start_turn(
        _caller(org), orchestrator.TurnRequest(surface=orchestrator.Surface.API, text="q", session_key="s")
    )
    await turn.wait_done()
    await asyncio.sleep(0)
    assert sum(e.name in ("turn.completed", "error") for e in turn.events) == 1
    assert turn.events[-1].name == "error" and turn.events[-1].data["code"] == code
    assert rt.registry.live_count() == 0


async def test_a_timeout_inside_the_runner_is_not_the_hard_timeout(org, rt):
    rt.runner = ScriptRunner(fail=TimeoutError())
    result = await orchestrator.run_turn(
        _caller(org), orchestrator.TurnRequest(surface=orchestrator.Surface.API, text="q", session_key="s")
    )
    assert result.status == "failed" and result.problem["code"] == errors.UNEXPECTED


async def test_a_stop_before_the_turn_first_runs_still_ends_it(org, rt):
    rt.runner = ScriptRunner()
    request = orchestrator.TurnRequest(surface=orchestrator.Surface.WEB, text="q", session_key="s")
    turn = await front_door.start_turn(_caller(org), request)
    front_door.cancel_turn(turn, "user")  # no await in between: the task has not taken its first step
    await asyncio.wait_for(turn.wait_done(), 2)
    assert turn.result().status == "cancelled"
    assert rt.registry.live_count() == 0
    again = await front_door.start_turn(_caller(org), request)  # the session is free again
    await asyncio.wait_for(again.wait_done(), 2)


async def test_cancelling_a_queued_turn_keeps_the_running_ones_counted(org, rt):
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    caller = _caller(org, user="customer-1")
    request = orchestrator.TurnRequest(surface=orchestrator.Surface.MESSAGING, text="q", session_key="chat")
    running = await front_door.start_turn(caller, request)
    queued = await front_door.start_turn(caller, request)
    assert queued.state == "queued"
    assert front_door.cancel_turn(queued, "user") == "cancelled"
    assert rt.registry._per_user[(org[0], "customer-1")] == 1  # the running turn still counts
    gate.set()
    await asyncio.wait_for(running.wait_done(), 2)
    await asyncio.sleep(0)
    assert (org[0], "customer-1") not in rt.registry._per_user


async def test_shutdown_ends_queued_and_running_turns(client, org, rt):
    from eurus_ai.chassis.lifecycle import Lifecycle

    rt.chassis = dataclasses.replace(client.app.state.chassis, lifecycle=Lifecycle())  # never drain the shared one
    rt.runner = ScriptRunner(gate=asyncio.Event())  # never opens
    caller = _caller(org, user="customer-1")
    request = orchestrator.TurnRequest(surface=orchestrator.Surface.MESSAGING, text="q", session_key="chat")
    running = await front_door.start_turn(caller, request)
    queued = await front_door.start_turn(caller, request)
    await asyncio.sleep(0)
    await asyncio.wait_for(front_door.shutdown(2), 5)
    assert running.result().status == "cancelled"
    assert queued.result().status == "failed" and queued.result().problem["status"] == 503
    assert rt.registry.live_count() == 0 and rt.chassis.lifecycle.draining


async def test_a_turn_past_its_hard_timeout_fails(org, rt):
    rt.settings = dataclasses.replace(rt.settings, turn_hard_timeout_s=0.05)
    rt.runner = ScriptRunner(gate=asyncio.Event())  # never opens
    result = await orchestrator.run_turn(
        _caller(org), orchestrator.TurnRequest(surface=orchestrator.Surface.API, text="q", session_key="s")
    )
    assert result.status == "failed" and result.problem["code"] == errors.HARD_TIMEOUT


async def test_cancel_on_disconnect_stops_the_turn_when_the_last_reader_leaves(org, rt):
    from eurus_ai.modules.orchestrator import sse

    rt.runner = ScriptRunner(gate=asyncio.Event())
    turn = await front_door.start_turn(
        _caller(org),
        orchestrator.TurnRequest(
            surface=orchestrator.Surface.API, text="q", session_key="s", cancel_on_disconnect=True
        ),
    )
    reader = sse.stream(turn, 0, 5)
    assert await reader.__anext__() == "retry: 3000\n\n"
    await reader.__anext__()  # turn.started
    await reader.aclose()  # the client left
    await asyncio.wait_for(turn.wait_done(), 2)
    assert turn.result().status == "cancelled"


async def test_without_cancel_on_disconnect_the_turn_goes_on(org, rt):
    from eurus_ai.modules.orchestrator import sse

    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    turn = await front_door.start_turn(
        _caller(org), orchestrator.TurnRequest(surface=orchestrator.Surface.WEB, text="q", session_key="s")
    )
    reader = sse.stream(turn, 0, 5)
    await reader.__anext__()
    await reader.aclose()
    gate.set()
    await asyncio.wait_for(turn.wait_done(), 2)
    assert turn.result().text == "Twenty days."


# ------------------------------------------------------------------------------------------- messaging


@pytest.fixture
async def channel(org, rt):
    adapter = orchestrator.LoopbackAdapter(max_message_length=160)
    binding = orchestrator.ChannelBinding("loopback", "acct-1", TenantContext.for_job(org[0], org[1], "channel"))
    hub = orchestrator.ChannelHub()
    hub.register(binding, adapter)
    await hub.start()
    yield hub, adapter, binding
    await hub.stop(timeout_s=2)  # bounded: a failed test that left a turn waiting must not hang the run


def _msg(text="How many days of leave?", chat="chat-1", sender="+440000000001", **kw):
    return orchestrator.InboundMessage(chat_id=chat, sender_id=sender, text=text, message_id=uuid7(), **kw)


async def _rows(admin, org):
    cur = await admin.execute(
        f'SELECT part_index, part_count, status, attempts, content, last_error FROM "t_{org[0]}".chat_deliveries'
        " ORDER BY created_at, part_index"
    )
    return await cur.fetchall()


async def test_a_message_from_an_unregistered_account_is_dropped(channel, rt):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner()
    assert await hub.receive("loopback", "someone-else", _msg()) == "dropped"
    assert await hub.receive("whatsapp", "acct-1", _msg()) == "dropped"
    assert rt.runner.questions == [] and adapter.attempts == []


async def test_a_long_answer_arrives_as_ordered_parts_and_the_ledger_forgets_the_text(channel, rt, admin, org):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=(" ".join(f"word{i}" for i in range(80)),))
    message = _msg()
    assert await hub.receive("loopback", "acct-1", message) == "started"
    await asyncio.wait_for(hub.idle(), 10)
    assert len(adapter.sent) > 1
    assert all(len(content) <= 160 for _, content, _ in adapter.sent)
    assert [reply_to for _, _, reply_to in adapter.sent] == [message.message_id] + [None] * (len(adapter.sent) - 1)
    assert adapter.sent[0][1].endswith(f"(1/{len(adapter.sent)})")
    rows = await _rows(admin, org)
    assert [r[0] for r in rows] == list(range(1, len(adapter.sent) + 1))
    assert {(r[2], r[3], r[4]) for r in rows} == {("delivered", 1, "")}


async def test_the_placeholder_answer_reaches_the_person_as_a_fixed_text(channel, rt):
    hub, adapter, _ = channel
    assert await hub.receive("loopback", "acct-1", _msg()) == "started"
    await asyncio.wait_for(hub.idle(), 10)
    assert [c for _, c, _ in adapter.sent] == [hub_module.TEXT_FAILED]


async def test_messages_sent_while_an_answer_is_written_wait_their_turn(channel, rt):
    hub, adapter, _ = channel
    gate = asyncio.Event()

    class Echo(ScriptRunner):
        async def run(self, turn):  # answers each turn with its own question (no state shared between turns)
            self.questions.append(turn.request.text)
            turn.emit(TURN_STARTED, started_payload(turn))
            await gate.wait()
            # The first answer is long (several parts, so slower to send) and the second short: the short one must
            # still arrive after it.
            words = " ".join(f"w{i}" for i in range(60)) if turn.request.text == "first" else ""
            turn.emit(DELTA, {"text": f"About: {turn.request.text} {words}".strip()})
            turn.complete(answer_status="answered", finish_reason="stop")

    rt.runner = Echo(gate=gate)
    assert await hub.receive("loopback", "acct-1", _msg("first")) == "started"
    assert await hub.receive("loopback", "acct-1", _msg("second")) == "queued"
    assert await hub.receive("loopback", "acct-1", _msg("other chat", chat="chat-2")) == "started"
    gate.set()
    await asyncio.wait_for(hub.idle(), 10)
    chat1 = [c for chat, c, _ in adapter.sent if chat == "chat-1"]
    assert len(chat1) > 2
    assert chat1[0].startswith("About: first") and chat1[-1] == "About: second"
    assert rt.runner.questions.index("first") < rt.runner.questions.index("second")


async def test_a_full_queue_gets_one_short_notice(channel, rt):
    hub, adapter, _ = channel
    rt.registry.settings = dataclasses.replace(rt.settings, max_queued_per_session=1)
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    assert await hub.receive("loopback", "acct-1", _msg("1")) == "started"
    assert await hub.receive("loopback", "acct-1", _msg("2")) == "queued"
    assert await hub.receive("loopback", "acct-1", _msg("3")) == "refused"
    assert [c for _, c, _ in adapter.sent] == [hub_module.TEXT_WAIT]
    gate.set()
    await asyncio.wait_for(hub.idle(), 10)
    assert rt.runner.questions == ["1", "2"]


async def test_in_a_group_each_person_has_their_own_session(channel, rt):
    hub, adapter, _ = channel
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    group = {"chat": "group-1", "chat_type": "group"}
    assert await hub.receive("loopback", "acct-1", _msg("a", sender="p1", **group)) == "started"
    assert await hub.receive("loopback", "acct-1", _msg("b", sender="p2", **group)) == "started"
    assert await hub.receive("loopback", "acct-1", _msg("c", sender="p1", **group)) == "queued"
    gate.set()
    await asyncio.wait_for(hub.idle(), 10)


async def test_an_empty_message_is_ignored(channel, rt):
    hub, adapter, _ = channel
    assert await hub.receive("loopback", "acct-1", _msg("   ")) == "dropped"
    assert adapter.attempts == []


async def test_an_uncertain_failure_is_retried_with_a_duplicate_note(channel, rt, admin, org):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    adapter.fail_next(SEND(False, error_kind="transient"))
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 10)
    assert [c for _, c, _ in adapter.attempts] == ["Twenty days.", delivery.DUPLICATE_NOTE + "Twenty days."]
    assert [r[2:4] for r in await _rows(admin, org)] == [("delivered", 2)]


async def test_a_rate_limit_is_retried_without_a_note(channel, rt):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    adapter.fail_next(SEND(False, error_kind="rate_limited", retry_after_s=0.01))
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 10)
    assert [c for _, c, _ in adapter.attempts] == ["Twenty days.", "Twenty days."]


async def test_an_adapter_that_raises_counts_as_uncertain(channel, rt):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    adapter.fail_next(ConnectionError("reset"))
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 10)
    assert adapter.sent[-1][1] == delivery.DUPLICATE_NOTE + "Twenty days."


async def test_a_final_refusal_is_not_retried_and_stops_the_later_parts(channel, rt, admin, org):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=(" ".join(f"word{i}" for i in range(80)),))
    adapter.fail_next(SEND(False, error_kind="forbidden"))
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 10)
    assert len(adapter.attempts) == 1 and adapter.sent == []
    rows = await _rows(admin, org)
    assert rows[0][2:6] == ("abandoned", 1, "", "forbidden")
    # The later parts are given up with it, at once: nothing can send them later, not even a restart.
    assert len(rows) > 1 and all(r[2] == "abandoned" and r[4] == "" for r in rows[1:])


async def test_after_a_give_up_a_restart_sends_none_of_that_reply(channel, rt, admin, org):
    hub, adapter, binding = channel
    rt.runner = ScriptRunner(deltas=(" ".join(f"word{i}" for i in range(80)),))
    adapter.fail_next(SEND(False, error_kind="forbidden"))
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 10)
    attempts = len(adapter.attempts)
    restarted = orchestrator.ChannelHub()
    restarted.register(binding, adapter)
    assert await restarted.start() == 0
    assert len(adapter.attempts) == attempts
    assert {r[2] for r in await _rows(admin, org)} == {"abandoned"}


async def test_a_platform_asking_for_a_long_wait_gets_the_part_given_up(channel, rt, admin, org):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    adapter.fail_next(SEND(False, error_kind="rate_limited", retry_after_s=86_400))
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 5)  # never sleeps for a day
    assert len(adapter.attempts) == 1
    assert [r[2:6] for r in await _rows(admin, org)] == [("abandoned", 1, "", "rate_limited")]


async def test_a_send_that_hangs_counts_as_uncertain(channel, rt):
    hub, adapter, _ = channel
    rt.settings = dataclasses.replace(rt.settings, delivery_send_timeout_s=0.05)
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    real_send, calls = adapter.send, []

    async def hang_once(chat_id, content, reply_to=None):
        calls.append(content)
        if len(calls) == 1:
            await asyncio.Event().wait()  # never answers
        return await real_send(chat_id, content, reply_to)

    adapter.send = hang_once
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 5)
    assert calls == ["Twenty days.", delivery.DUPLICATE_NOTE + "Twenty days."]


async def test_a_message_delivered_twice_is_answered_once(channel, rt):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    message = _msg()
    assert await hub.receive("loopback", "acct-1", message) == "started"
    assert await hub.receive("loopback", "acct-1", message) == "dropped"
    await asyncio.wait_for(hub.idle(), 10)
    assert await hub.receive("loopback", "acct-1", message) == "dropped"  # also after the reply went out
    assert rt.runner.questions == ["How many days of leave?"]
    assert [c for _, c, _ in adapter.sent] == ["Twenty days."]


async def test_a_too_long_message_is_told_so(channel, rt):
    hub, adapter, _ = channel
    assert await hub.receive("loopback", "acct-1", _msg("x" * 40_000)) == "refused"
    assert [c for _, c, _ in adapter.sent] == [hub_module.TEXT_TOO_LONG]


async def test_one_account_that_fails_to_start_does_not_stop_the_others(client, org, rt):
    class Broken(orchestrator.LoopbackAdapter):
        async def connect(self) -> bool:
            raise ConnectionError("down")

    ctx = TenantContext.for_job(org[0], org[1], "channel")
    good = orchestrator.LoopbackAdapter()
    hub = orchestrator.ChannelHub()
    hub.register(orchestrator.ChannelBinding("loopback", "acct-broken", ctx), Broken())
    hub.register(orchestrator.ChannelBinding("loopback", "acct-good", ctx), good)
    assert await hub.start() == 0
    assert good.connected


async def test_too_many_failures_abandon_the_part(channel, rt, admin, org):
    hub, adapter, _ = channel
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    adapter.fail_next(*[SEND(False, error_kind="unknown")] * 3)
    await hub.receive("loopback", "acct-1", _msg())
    await asyncio.wait_for(hub.idle(), 10)
    assert len(adapter.attempts) == 3 and adapter.sent == []
    assert [r[2:6] for r in await _rows(admin, org)] == [("abandoned", 3, "", "unknown")]


async def test_after_a_restart_owed_parts_are_sent_in_order(client, org, rt, admin):
    db = client.app.state.chassis.db
    binding = orchestrator.ChannelBinding("loopback", "acct-r", TenantContext.for_job(org[0], org[1], "channel"))
    ctx = binding.tenant
    # Three replies left behind by a crash: never sent; in flight; and one older than a day.
    never = await ledger.record(
        db, ctx, turn_id=uuid7(), binding=binding, chat_id="c1", reply_to="m1", parts=["one (1/2)", "two (2/2)"]
    )
    in_flight = await ledger.record(
        db, ctx, turn_id=uuid7(), binding=binding, chat_id="c2", reply_to=None, parts=["three"]
    )
    await ledger.mark_attempting(db, ctx, in_flight[0].delivery_id)
    stale = await ledger.record(db, ctx, turn_id=uuid7(), binding=binding, chat_id="c3", reply_to=None, parts=["old"])
    await admin.execute(
        f"UPDATE \"t_{org[0]}\".chat_deliveries SET created_at = now() - interval '2 days' WHERE delivery_id = %s",
        (stale[0].delivery_id,),
    )
    # A part waiting out its back-off holds back the parts after it.
    waiting = await ledger.record(
        db, ctx, turn_id=uuid7(), binding=binding, chat_id="c4", reply_to=None, parts=["later (1/2)", "after (2/2)"]
    )
    await ledger.mark_attempting(db, ctx, waiting[0].delivery_id)
    await ledger.mark_failed(
        db, ctx, waiting[0].delivery_id, "transient", give_up=False, retry_not_before=datetime(2999, 1, 1, tzinfo=UTC)
    )
    assert never[0].status == "pending"

    adapter = orchestrator.LoopbackAdapter()
    hub = orchestrator.ChannelHub()
    hub.register(binding, adapter)
    assert await hub.start() == 3
    assert adapter.sent == [
        ("c1", "one (1/2)", "m1"),
        ("c1", "two (2/2)", None),
        ("c2", delivery.DUPLICATE_NOTE + "three", None),  # the platform may already have it
    ]
    cur = await admin.execute(
        f'SELECT status, last_error FROM "t_{org[0]}".chat_deliveries WHERE delivery_id = %s', (stale[0].delivery_id,)
    )
    assert await cur.fetchone() == ("abandoned", "stale")


async def test_the_sweep_deletes_old_closed_rows_only(client, org, rt, admin):
    db = client.app.state.chassis.db
    binding = orchestrator.ChannelBinding("loopback", "acct-s", TenantContext.for_job(org[0], org[1], "channel"))
    rows = []
    for t in ("old", "new", "open"):
        rows += await ledger.record(
            db, binding.tenant, turn_id=uuid7(), binding=binding, chat_id="c", reply_to=None, parts=[t]
        )
    for r in rows[:2]:
        await ledger.mark_delivered(db, binding.tenant, r.delivery_id, "pm")
    await admin.execute(
        f"UPDATE \"t_{org[0]}\".chat_deliveries SET updated_at = now() - interval '8 days' WHERE delivery_id = ANY(%s)",
        ([rows[0].delivery_id, rows[2].delivery_id],),
    )
    report = await ledger.sweep(client.app.state.chassis, 7, 86_400)
    assert report["deletedDeliveries"] >= 1
    cur = await admin.execute(f'SELECT delivery_id::text FROM "t_{org[0]}".chat_deliveries ORDER BY created_at')
    # The old delivered row is gone; the new delivered one and the old OPEN one stay.
    assert [r[0] for r in await cur.fetchall()] == [rows[1].delivery_id, rows[2].delivery_id]


async def test_the_module_declares_its_table_and_sweep(org, client):
    names = [j.name for j in orchestrator.periodic_jobs]
    assert names == ["orchestrator.delivery_retention"]
    assert orchestrator.info.status == "in_progress"


# ------------------------------------------------------------------------------------------- the contract


def test_every_chat_route_is_in_the_contract():
    import yaml

    from .conftest import REPO

    spec = yaml.safe_load((REPO / "contracts/openapi/ai.yaml").read_text())
    # The contract names path parameters in camelCase; the code in snake_case.
    routes = {
        (r.path.replace("{conversation_id}", "{conversationId}").replace("{turn_id}", "{turnId}"), m.lower())
        for r in orchestrator.router.routes
        for m in r.methods
    }
    declared = {(p, m) for p, ops in spec["paths"].items() for m in ops if p.startswith("/api/v1/chat")}
    # Contract first (piece 9.0): a declared route not built yet is listed here with the piece that builds it.
    not_built_yet = {("/api/v1/chat/turns/{turnId}", "get")}  # piece 9.1, with the turn trace
    assert routes == declared - not_built_yet
    assert routes == {
        ("/api/v1/chat/conversations/{conversationId}/turns", "post"),
        ("/api/v1/chat/turns/{turnId}/events", "get"),
        ("/api/v1/chat/turns/{turnId}:cancel", "post"),
    }


async def test_the_json_result_matches_the_contract(client, signer, org, rt):
    import yaml

    from .conftest import REPO

    rt.runner = ScriptRunner()
    r = await _ask(client, _token(signer, org, channel="api"), accept="application/json")
    spec = yaml.safe_load((REPO / "contracts/openapi/ai.yaml").read_text())
    schema = spec["components"]["schemas"]["TurnResult"]
    body = r.json()
    assert set(body) <= set(schema["properties"])
    # Contract first (piece 9.0): fields the contract requires that the entry layer does not send yet, each with the
    # piece that adds it. The list must only shrink.
    pending = {"protocol", "noAnswerReason", "persistence", "textSha256"}  # 9.1 (protocol, persistence), 9.3, 9.4
    assert set(schema["required"]) - set(body) == pending
    for code in (errors.SURFACE_REFUSED, errors.USER_LIMIT, errors.SESSION_QUEUE_FULL, errors.NOT_BUILT):
        assert code in json.loads((REPO / "contracts/errors.json").read_text())


# ------------------------------------------------------------------------------------------- many organizations


@pytest.fixture
async def org2(tenants, client):
    org_key, org_id = await tenants.create()
    assert await client.app.state.chassis.migrator.ensure_ready(org_key)
    return org_key, org_id


async def test_one_busy_organization_cannot_take_every_slot(client, signer, org, org2, rt):
    rt.registry.settings = dataclasses.replace(rt.settings, max_turns_per_tenant=2)
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    busy_org = [asyncio.create_task(_ask(client, _token(signer, org, sub=f"a{i}"))) for i in range(2)]
    await _until(lambda: rt.registry.tenant_count(org[0]) == 2)
    third = await _ask(client, _token(signer, org, sub="a3"))
    assert (third.status_code, third.json()["code"], third.headers["retry-after"]) == (429, errors.TENANT_LIMIT, "2")
    other_org = asyncio.create_task(_ask(client, _token(signer, org2, sub="b1")))  # still served
    await _until(lambda: rt.registry.tenant_count(org2[0]) == 1)
    gate.set()
    for t in [*busy_org, other_org]:
        assert (await t).status_code == 200
    assert rt.registry.tenant_count(org[0]) == rt.registry.tenant_count(org2[0]) == 0


async def test_one_busy_organization_cannot_push_out_the_others_finished_turns(org, org2, rt):
    rt.registry.settings = dataclasses.replace(rt.settings, retained_turns=16, retained_turns_per_tenant=4)
    rt.runner = ScriptRunner()

    async def finished(o, i):
        request = orchestrator.TurnRequest(
            surface=orchestrator.Surface.API, text="q", session_key=f"s{i}", idempotency_key=f"k{i}"
        )
        turn = await front_door.start_turn(_caller(o), request)
        await asyncio.wait_for(turn.wait_done(), 2)
        await asyncio.sleep(0)
        return turn

    kept = await finished(org2, 0)
    for i in range(1, 40):  # the other organization answers many questions
        await finished(org, i)
    assert rt.registry.get(kept.turn_id) is kept
    assert rt.registry.by_idempotency_key(org2[0], "u1", "k0") is kept


async def test_the_same_ids_in_two_organizations_never_meet(client, signer, org, org2, rt):
    """Same conversation id, same retry key, same person id: still two turns, and neither can be read or stopped from
    the other organization."""
    gate = asyncio.Event()
    rt.runner = ScriptRunner(gate=gate)
    conversation, key = uuid7(), uuid7()
    a = asyncio.create_task(_ask(client, _token(signer, org, sub="same"), conversation, key=key))
    b = asyncio.create_task(_ask(client, _token(signer, org2, sub="same"), conversation, key=key))
    await _until(lambda: rt.registry.live_count() == 2)  # no 409 between them, no joining
    turn_a = next(t for t in rt.registry.live_turns() if t.caller.tenant.org_key == org[0])
    from_b = _token(signer, org2, sub="same")
    assert (await client.get(f"/api/v1/chat/turns/{turn_a.turn_id}/events", headers=from_b)).status_code == 404
    assert (await client.post(f"/api/v1/chat/turns/{turn_a.turn_id}:cancel", headers=from_b)).status_code == 404
    gate.set()
    ra, rb = await a, await b
    assert ra.headers["x-eurus-turn-id"] != rb.headers["x-eurus-turn-id"]
    assert events_of(ra.text)[-1][1] == events_of(rb.text)[-1][1] == "turn.completed"


async def test_channel_replies_stay_in_their_own_organization(client, org, org2, rt, admin):
    rt.runner = ScriptRunner(deltas=("Twenty days.",))
    hub = orchestrator.ChannelHub()
    adapters = {}
    for o, account in ((org, "acct-a"), (org2, "acct-b")):
        adapters[account] = orchestrator.LoopbackAdapter()
        hub.register(
            orchestrator.ChannelBinding("loopback", account, TenantContext.for_job(o[0], o[1], "channel")),
            adapters[account],
        )
    await hub.start()
    # The same chat and the same sender on both accounts: two sessions, two organizations.
    assert await hub.receive("loopback", "acct-a", _msg(chat="c", sender="+1")) == "started"
    assert await hub.receive("loopback", "acct-b", _msg(chat="c", sender="+1")) == "started"
    await asyncio.wait_for(hub.idle(), 10)
    assert len(adapters["acct-a"].sent) == len(adapters["acct-b"].sent) == 1
    for o in (org, org2):
        assert [r[2] for r in await _rows(admin, o)] == ["delivered"]  # each in its own schema


async def test_a_channel_account_belongs_to_one_organization(org, org2):
    hub = orchestrator.ChannelHub()
    mine = orchestrator.ChannelBinding("loopback", "acct-x", TenantContext.for_job(org[0], org[1], "channel"))
    hub.register(mine, orchestrator.LoopbackAdapter())
    hub.register(mine, orchestrator.LoopbackAdapter())  # the same organization again: fine (a reconfiguration)
    theirs = orchestrator.ChannelBinding("loopback", "acct-x", TenantContext.for_job(org2[0], org2[1], "channel"))
    with pytest.raises(ValueError, match="another organization"):
        hub.register(theirs, orchestrator.LoopbackAdapter())
