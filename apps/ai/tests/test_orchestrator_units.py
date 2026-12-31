"""The orchestrator's entry layer without a database: surfaces, policy, the live log, SSE, splitting (decision 0020)."""

import asyncio

import pytest

from eurus_ai.chassis.errors import Problem
from eurus_ai.chassis.settings import SettingsError
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules.orchestrator import errors, sse
from eurus_ai.modules.orchestrator.channels.chunking import INDICATOR_RESERVE, fence_opener_after, split_message
from eurus_ai.modules.orchestrator.live import LiveTurn
from eurus_ai.modules.orchestrator.policy import resolve_policy
from eurus_ai.modules.orchestrator.settings import OrchestratorSettings, load_orchestrator_settings
from eurus_ai.modules.orchestrator.surfaces import SPECS, Surface, http_surface
from eurus_ai.modules.orchestrator.turns import (
    DELTA,
    RETRACT,
    TURN_STARTED,
    Caller,
    TurnRequest,
    clean_question,
)

CTX = TenantContext("tunit", "0193a1c2-7f10-7a00-9000-000000000001", "u1", ("User",))


def _turn(surface: Surface = Surface.WEB, roles: tuple[str, ...] = ("User",)) -> LiveTurn:
    policy = resolve_policy(surface, roles, None, hard_timeout_s=60)
    return LiveTurn("t1", Caller(CTX, "u1", roles), TurnRequest(surface, "q", "s1"), policy)


# ------------------------------------------------------------------------------------------- surfaces and policy


@pytest.mark.parametrize(
    ("claim", "expected"),
    [
        ("web", Surface.WEB),
        ("api", Surface.API),
        ("widget", Surface.WIDGET),
        ("teams", None),  # Teams has its own entry point, never the chat route
        ("messaging", None),
        ("eval", None),
        ("WEB", None),  # exact values only
        ("", None),
        ("anything", None),
    ],
)
def test_the_http_surface_comes_from_the_token_claim_only(claim, expected):
    assert http_surface(claim) is expected


def test_every_surface_has_a_spec_and_only_built_ones_are_available():
    assert set(SPECS) == set(Surface)
    available = {s for s, spec in SPECS.items() if spec.available}
    assert available == {Surface.WEB, Surface.API, Surface.MESSAGING, Surface.EVAL}
    for spec in SPECS.values():
        assert spec.deliveries, spec
        # Unattended surfaces never queue behind a person's session, and only systems run unattended without a person.
        if spec.audience == "system":
            assert not spec.attended and spec.busy == "none"


def test_a_customer_role_makes_the_audience_customer_on_any_surface():
    assert resolve_policy(Surface.WEB, ("User",), None, hard_timeout_s=60).audience == "staff"
    assert resolve_policy(Surface.WEB, ("ExternalUser",), None, hard_timeout_s=60).audience == "customer"
    assert resolve_policy(Surface.API, ("User", "ExternalUser"), "result", hard_timeout_s=60).audience == "customer"
    assert resolve_policy(Surface.MESSAGING, (), None, hard_timeout_s=60).audience == "customer"


@pytest.mark.parametrize("surface", list(Surface))
def test_no_policy_allows_general_knowledge_or_tools_yet(surface):
    p = resolve_policy(surface, ("OrgAdmin",), None, hard_timeout_s=60)
    assert p.general_knowledge is False
    assert p.tools == ()
    assert p.delivery == SPECS[surface].deliveries[0]


def test_evaluation_turns_are_not_persisted_and_search_as_eval():
    p = resolve_policy(Surface.EVAL, (), None, hard_timeout_s=60)
    assert (p.persist, p.retrieval_origin, p.busy) == (False, "eval", "none")
    web = resolve_policy(Surface.WEB, ("User",), None, hard_timeout_s=60)
    assert (web.persist, web.retrieval_origin, web.busy) == (True, "chat", "reject")


def test_a_delivery_the_surface_does_not_offer_is_refused():
    with pytest.raises(ValueError):
        resolve_policy(Surface.WEB, ("User",), "result", hard_timeout_s=60)
    assert resolve_policy(Surface.API, ("User",), "result", hard_timeout_s=60).delivery == "result"


# ------------------------------------------------------------------------------------------- the question


def test_the_question_is_normalised_and_bounded():
    assert clean_question("  Cafe\u0301 hours?\n") == "Café hours?"
    with pytest.raises(Problem) as empty:
        clean_question(" \n\t ")
    assert empty.value.code == errors.QUESTION_EMPTY
    assert clean_question("x" * 32_000) == "x" * 32_000
    with pytest.raises(Problem) as long:
        clean_question("x" * 32_001)
    assert long.value.code == errors.QUESTION_TOO_LONG


# ------------------------------------------------------------------------------------------- the live log


async def test_the_log_numbers_events_without_gaps_and_ends_once():
    turn = _turn()
    turn.emit(TURN_STARTED, {})
    turn.emit(DELTA, {"text": "a"})
    turn.complete(answer_status="answered", finish_reason="stop")
    assert [e.seq for e in turn.events] == [1, 2, 3]
    assert turn.terminal and turn.state == "done"
    with pytest.raises(RuntimeError):
        turn.emit(DELTA, {"text": "late"})


async def test_a_reader_waits_and_is_woken_by_the_next_event():
    turn = _turn()
    assert await turn.wait_after(0, 0.01) is False  # nothing yet: a keep-alive is due
    waiter = asyncio.create_task(turn.wait_after(0, 5))
    await asyncio.sleep(0)
    turn.emit(TURN_STARTED, {})
    assert await asyncio.wait_for(waiter, 1) is True


async def test_the_result_joins_deltas_and_honours_a_retraction():
    turn = _turn()
    turn.emit(DELTA, {"text": "Twenty "})
    turn.emit(DELTA, {"text": "days."})
    turn.complete(answer_status="answered", finish_reason="stop")
    r = turn.result()
    assert (r.status, r.text, r.answer_status) == ("completed", "Twenty days.", "answered")

    retracted = _turn()
    retracted.emit(DELTA, {"text": "A guess"})
    retracted.emit(RETRACT, {"reason": "no_answer", "replacementText": "I couldn't find this."})
    retracted.complete(answer_status="no_answer", finish_reason="stop", no_answer_reason="sentinel")
    assert retracted.result().text == "I couldn't find this."


async def test_a_failed_turn_carries_its_problem():
    turn = _turn()
    turn.fail(errors.not_built())
    r = turn.result()
    assert r.status == "failed"
    assert r.problem["code"] == errors.NOT_BUILT and r.problem["status"] == 503
    assert r.problem["retryable"] is False
    assert r.problem["instance"] == "/api/v1/chat/turns/t1"


async def test_a_cancelled_turn_reads_as_cancelled():
    turn = _turn()
    turn.complete(answer_status="cancelled", finish_reason="cancelled")
    assert turn.result().status == "cancelled"


# ------------------------------------------------------------------------------------------- SSE


def test_sse_events_have_the_turn_and_sequence_in_their_id():
    turn = _turn()
    event = turn.emit(DELTA, {"text": "Line one\nline two é"})
    out = sse.format_event("t1", event)
    assert out == 'id: t1:1\nevent: delta\ndata: {"text":"Line one\\nline two é"}\n\n'
    assert out.count("\n") == 4  # JSON keeps a newline in the text on one data line


@pytest.mark.parametrize(
    ("header", "seq"),
    [(None, 0), ("", 0), ("t1:4", 4), (" t1:12 ", 12), ("t2:4", 0), ("t1:x", 0), ("t1:-1", 0), ("4", 0)],
)
def test_last_event_id_only_counts_for_the_same_turn(header, seq):
    assert sse.parse_last_event_id("t1", header) == seq


async def test_the_stream_sends_retry_then_events_then_ends_after_the_terminal_one():
    turn = _turn()
    turn.emit(TURN_STARTED, {"turnId": "t1"})
    turn.emit(DELTA, {"text": "a"})
    turn.complete(answer_status="answered", finish_reason="stop")
    chunks = [c async for c in sse.stream(turn, 0, 5)]
    assert chunks[0] == "retry: 3000\n\n"
    assert [c.split("\n")[1] for c in chunks[1:]] == ["event: turn.started", "event: delta", "event: turn.completed"]
    resumed = [c async for c in sse.stream(turn, 2, 5)]
    assert len(resumed) == 2 and "event: turn.completed" in resumed[1]
    assert turn.readers == 0


async def test_the_stream_pings_while_nothing_happens():
    turn = _turn()
    gen = sse.stream(turn, 0, 0.01)
    assert await gen.__anext__() == "retry: 3000\n\n"
    assert await gen.__anext__() == ": ping\n\n"
    await gen.aclose()
    assert turn.readers == 0


# ------------------------------------------------------------------------------------------- settings


def test_settings_defaults_and_strict_checks():
    s = load_orchestrator_settings({})
    assert s == OrchestratorSettings()
    assert (s.max_turns_per_user, s.max_queued_per_session, s.sse_resume_ttl_s) == (3, 5, 600.0)
    assert (s.max_concurrent_turns, s.max_turns_per_tenant) == (64, 32)  # one organization gets half the process
    custom = load_orchestrator_settings({"EURUS_ORCHESTRATOR_MAX_QUEUED_PER_SESSION": "0"})
    assert custom.max_queued_per_session == 0
    with pytest.raises(SettingsError) as bad:
        load_orchestrator_settings(
            {"EURUS_ORCHESTRATOR_MAX_TURNS_PER_USER": "0", "EURUS_ORCHESTRATOR_SSE_HEARTBEAT_SEC": "fast"}
        )
    assert "MAX_TURNS_PER_USER" in str(bad.value) and "SSE_HEARTBEAT_SEC" in str(bad.value)


# ------------------------------------------------------------------------------------------- splitting


def _bare(parts: list[str]) -> list[str]:
    """The parts without their (i/n) markers."""
    n = len(parts)
    return [p.removesuffix(f" ({i + 1}/{n})") for i, p in enumerate(parts)] if n > 1 else parts


def test_a_short_answer_is_one_message_without_a_marker():
    assert split_message("Twenty days.", 160) == ["Twenty days."]


def test_a_long_answer_splits_under_the_limit_at_spaces_with_markers():
    text = " ".join(f"word{i}" for i in range(200))
    parts = split_message(text, 160)
    assert len(parts) > 1
    assert all(len(p) <= 160 for p in parts)
    assert parts[0].endswith(f" (1/{len(parts)})") and parts[-1].endswith(f" ({len(parts)}/{len(parts)})")
    assert " ".join(_bare(parts)).split() == text.split()  # nothing lost, nothing cut inside a word


def test_a_code_block_is_closed_and_reopened_with_its_language():
    code = "\n".join(f"print({i})" for i in range(60))
    text = f"Run this:\n```python\n{code}\n```\nDone."
    parts = split_message(text, 200)
    assert len(parts) > 2
    for p in _bare(parts):
        assert fence_opener_after(p) is None, p  # every part stands alone: no fence left open
    assert all(p.startswith("```python") for p in _bare(parts)[1:-1])


def test_inline_code_and_links_are_never_cut_open():
    text = ("See `config value here` and [the leave policy](https://example.test/leave) now. " * 12).strip()
    for p in _bare(split_message(text, 120)):
        assert (p.count("`") % 2) == 0, p
        assert p.count("[") == p.count("]("), p


def test_a_table_that_fits_moves_whole_and_a_big_one_repeats_its_header():
    table = "| Day | Hours |\n|---|---|\n" + "\n".join(f"| d{i} | {i} |" for i in range(6))
    text = "x " * 50 + "\n\n" + table
    parts = _bare(split_message(text, 140))
    assert any(p.startswith("| Day | Hours |") and p.count("\n") == 7 for p in parts)

    big = "| Day | Hours |\n|---|---|\n" + "\n".join(f"| day{i} | {i} hours |" for i in range(40))
    for p in _bare(split_message(big, 200)):
        assert p.startswith("| Day | Hours |\n|---|---|"), p


def test_length_can_be_counted_the_way_the_channel_counts_it():
    def utf16(s: str) -> int:
        return len(s.encode("utf-16-le")) // 2

    text = "😀 " * 120  # each emoji is 2 UTF-16 units
    parts = split_message(text, 100, utf16)
    assert all(utf16(p) <= 100 for p in parts)
    assert len(parts) > 1


def test_a_tiny_limit_still_ends():
    parts = split_message("abcdefghij" * 5, INDICATOR_RESERVE + 3)
    assert "".join(_bare(parts)).replace(" ", "") == "abcdefghij" * 5


# ------------------------------------------------------------------------------------------- review fixes


@pytest.mark.parametrize("header", ["t1:\u00b2", "t1:" + "9" * 5000, "t1:-1", "t1:1.5"])
def test_a_strange_last_event_id_means_from_the_start(header):
    assert sse.parse_last_event_id("t1", header) == 0


async def test_a_reader_ahead_of_the_log_gets_it_from_the_start():
    turn = _turn()
    turn.emit("turn.started", {"turnId": turn.turn_id})
    turn.complete(answer_status="answered", finish_reason="stop")
    frames = [f async for f in sse.stream(turn, 999, 5)]
    assert sum(f.startswith("id:") for f in frames) == 2  # both events, the terminal one included


def test_a_cut_inside_code_keeps_its_indentation_and_closes_its_fence():
    text = "Intro\n```python\n" + "".join(f"def f{i}():\n    return {i}\n" for i in range(40)) + "```"
    parts = split_message(text, 200)
    assert len(parts) > 2
    for part in parts:
        body, marker = part.rsplit("\n", 1)
        assert marker.startswith("(") and body.endswith("```")  # the marker is on its own line after the fence
        for line in body.split("\n"):
            assert not line.startswith("return"), part  # never stripped of its indentation


def test_a_huge_question_is_refused_before_it_is_normalized():
    with pytest.raises(Problem) as err:
        clean_question("a" * 1_000_000)
    assert err.value.code == errors.QUESTION_TOO_LONG


def test_a_share_larger_than_the_whole_is_refused():
    with pytest.raises(SettingsError):
        load_orchestrator_settings({"EURUS_ORCHESTRATOR_MAX_CONCURRENT_TURNS_PER_POD": "8"})
    with pytest.raises(SettingsError):
        load_orchestrator_settings({"EURUS_ORCHESTRATOR_RETAINED_TURNS": "16"})
