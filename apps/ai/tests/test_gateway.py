"""The model gateway (step 6): call shape, stream contract, time limits, cancellation, metering, vector spaces, the
`local` provider and the production guard. Rules G1-G12 of the step 6 design; no database or network needed."""

import asyncio
import dataclasses
import json
import logging
import math
import time
from pathlib import Path

import pytest

from eurus_ai.chassis.settings import SettingsError
from eurus_ai.chassis.tenant import TenantContext
from eurus_ai.modules import gateway as g
from eurus_ai.modules.gateway.adapters.local import NO_ANSWER, SCRIPTS, embed_text
from eurus_ai.modules.gateway.config import load_gateway_settings
from eurus_ai.modules.gateway.errors import CODES

TENANT = TenantContext.for_job("acme", "0193a000-0000-7000-8000-000000000001", "test")
SOURCES = g.source_block(
    1, "Invoices are rejected when the purchase order number is missing. Payment runs on Fridays."
) + g.source_block(2, "Refunds take five working days. Contact finance for urgent refunds.")


def make(env: dict | None = None) -> tuple[g.Gateway, g.MemorySink]:
    sink = g.MemorySink()
    return g.Gateway(load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1", **(env or {})}), sink), sink


def local(gw: g.Gateway):
    return gw.register.adapters["local"]


def ctx(purpose: str = "answer.generate", **ids) -> g.CallContext:
    return g.CallContext(tenant=TENANT, purpose=purpose, **ids)


def ask(question: str, *, purpose: str = "answer.generate", **kw) -> g.ChatRequest:
    prompt = SOURCES + g.question_block(question)
    return g.ChatRequest(g.ModelClass.CHAT_STANDARD, ctx(purpose), (g.Message.user(prompt),), **kw)


async def events(gw: g.Gateway, req: g.ChatRequest) -> list:
    return [e async for e in gw.chat_stream(req)]


# ---------------------------------------------------------------------------------------------- the call shape (G1, G2)


async def test_an_unknown_class_or_a_model_id_is_an_invalid_request_not_a_500():
    gw, sink = make()
    for bad in ("gpt-4o", "chat.standrd", "embed.default"):
        evs = await events(gw, g.ChatRequest(bad, ctx(), (g.Message.user("hi"),)))
        assert len(evs) == 1 and isinstance(evs[0], g.StreamError) and evs[0].code == "EUR-LLM-0016", bad
    assert sink.records == [], "nothing reached a provider, so nothing is metered"


def test_the_call_context_takes_its_tenant_only_from_a_tenant_context():
    with pytest.raises(TypeError):
        g.CallContext(tenant="acme", purpose="answer.generate")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        g.CallContext(tenant=TENANT, purpose="Answer the user nicely")  # never free text
    with pytest.raises(ValueError):
        g.CallContext(tenant=TENANT, purpose="answer.generate", conversation_id="not-a-uuid")


async def test_the_usage_record_belongs_to_the_context_tenant_and_carries_its_references():
    gw, sink = make()
    req = g.ChatRequest(
        "chat.standard",
        ctx(conversation_id="0193a000-0000-7000-8000-00000000000c", turn_id="0193a000-0000-7000-8000-00000000000d"),
        (g.Message.user(SOURCES + g.question_block("When are invoices rejected?")),),
        metadata=(("orgKey", "someone-else"),),
    )
    await events(gw, req)
    [rec] = sink.records
    d = rec.to_dict()
    assert d["orgKey"] == "acme" and d["subject"]["conversationId"].endswith("0c") and d["operation"] == "chat"
    assert d["modelClass"] == "chat.standard" and d["deployment"]["deploymentId"] == "local-chat"


async def test_request_rules_prefill_tool_names_and_output_size():
    gw, _ = make()
    base = ask("When are invoices rejected?")
    bad = [
        g.ChatRequest("chat.standard", ctx(), (g.Message.user("q"), g.Message.assistant("Sure, the answer is"))),
        g.ChatRequest("chat.standard", ctx(), (g.Message.user("q"),), tools=(g.Tool("bad name!", "", {}),)),
        g.ChatRequest("chat.standard", ctx(), (g.Message.user("q"),), generation=g.Generation(max_output_tokens=0)),
        g.ChatRequest("chat.standard", ctx(), ()),
    ]
    for req in bad:
        [err] = await events(gw, req)
        assert err.code == "EUR-LLM-0016"
    assert isinstance((await events(gw, base))[-1], g.MessageEnd)


# ---------------------------------------------------------------------------------------------- the stream (G3, G4, G6)


async def test_a_normal_answer_cites_its_source_and_ends_with_one_message_end():
    gw, sink = make()
    evs = await events(gw, ask("When are invoices rejected?"))
    assert isinstance(evs[0], g.MessageStart) and evs[0].deployment_id == "local-chat"
    text = "".join(e.text for e in evs if isinstance(e, g.ContentDelta))
    assert "purchase order number is missing [1]" in text
    end = evs[-1]
    assert isinstance(end, g.MessageEnd) and end.finish_reason == "stop" and end.usage.estimated
    assert end.usage.output_tokens == math.ceil(len(text) / 3.5)
    [rec] = sink.records
    assert rec.outcome == "success" and rec.usage_id == end.usage_id and rec.ttft_ms is not None


async def test_the_local_answer_declines_when_nothing_matches_and_is_deterministic():
    gw, _ = make()
    first = await events(gw, ask("What colour is the office cat?"))
    text = "".join(e.text for e in first if isinstance(e, g.ContentDelta))
    assert text == NO_ANSWER
    again = await events(gw, ask("When are invoices rejected?"))
    once_more = await events(gw, ask("When are invoices rejected?"))
    assert [e.text for e in again if isinstance(e, g.ContentDelta)] == [
        e.text for e in once_more if isinstance(e, g.ContentDelta)
    ]


EXPECTED_ENDINGS = {
    None: ("end", "stop", "success"),
    "refusal": ("end", "refusal", "success"),
    "content_filter": ("end", "content_filter", "success"),
    "length": ("end", "length", "success"),
    "error_before_start": ("error", "EUR-LLM-0007", "error"),
    "error_mid_stream": ("error", "EUR-LLM-0007", "error"),
    "rate_limited": ("error", "EUR-LLM-0006", "error"),
    "slow_first_token": ("error", "EUR-LLM-0008", "timeout"),
    "stall": ("error", "EUR-LLM-0008", "timeout"),
    "reasoning": ("error", "EUR-LLM-0008", "timeout"),
    "think_mid_answer": ("end", "stop", "success"),
}


@pytest.mark.parametrize("script", list(EXPECTED_ENDINGS), ids=lambda s: s or "normal")
async def test_every_ending_is_exactly_one_final_event_and_one_usage_record(script):
    gw, sink = make()
    local(gw).script = script
    req = ask("When are invoices rejected?", timeouts=g.Timeouts(first_token_ms=300, idle_ms=300, total_ms=2000))
    evs = await events(gw, req)
    finals = [e for e in evs if isinstance(e, g.MessageEnd | g.StreamError)]
    assert len(finals) == 1 and finals[0] is evs[-1], "exactly one final event, and it is the last"
    kind, value, outcome = EXPECTED_ENDINGS[script]
    if kind == "end":
        assert isinstance(evs[-1], g.MessageEnd) and evs[-1].finish_reason == value
    else:
        assert isinstance(evs[-1], g.StreamError) and evs[-1].code == value
    assert [r.outcome for r in sink.records] == [outcome]
    assert local(gw).counters.opened == local(gw).counters.closed == 1, "the provider stream was closed once"
    if script == "error_before_start":
        assert not any(isinstance(e, g.MessageStart) for e in evs), "nothing started"
    if script == "refusal":
        assert evs[-1].refusal.category == "test"


async def test_a_refusal_is_a_result_and_an_error_raises_from_chat():
    gw, _ = make()
    local(gw).script = "refusal"
    result = await gw.chat(ask("anything"))
    assert result.finish_reason == "refusal" and result.text == ""
    local(gw).script = "rate_limited"
    with pytest.raises(g.GatewayError) as err:
        await gw.chat(ask("anything"))
    assert err.value.code == "EUR-LLM-0006" and err.value.retry_after_seconds == 2


async def test_chat_collects_the_same_answer_as_the_stream():
    gw, _ = make()
    streamed = "".join(
        e.text for e in await events(gw, ask("How long do refunds take?")) if isinstance(e, g.ContentDelta)
    )
    result = await gw.chat(ask("How long do refunds take?"))
    assert result.text == streamed and "[2]" in result.text and result.deployment_id == "local-chat"


# ---------------------------------------------------------------------------------------------- time limits (G5)


async def test_each_clock_is_named_in_the_usage_record():
    for script, clock in (("slow_first_token", "first-token"), ("stall", "idle"), ("reasoning", "first-token")):
        gw, sink = make()
        local(gw).script = script
        await events(gw, ask("When are invoices rejected?", timeouts=g.Timeouts(first_token_ms=200, idle_ms=200)))
        assert sink.records[0].deadline == clock, script


async def test_the_total_limit_ends_a_slow_but_steady_stream():
    gw, sink = make({"EURUS_MODEL_GATEWAY_LOCAL_DELAY_MS": "60"})
    started = time.monotonic()
    evs = await events(gw, ask("When are invoices rejected?", timeouts=g.Timeouts(total_ms=250)))
    assert evs[-1].code == "EUR-LLM-0008" and sink.records[0].deadline == "total"
    assert time.monotonic() - started < 1
    assert any(isinstance(e, g.ContentDelta) for e in evs) and sink.records[0].usage.output_tokens > 0


async def test_a_caller_may_lower_a_limit_but_never_raise_it():
    gw, _ = make()
    [err] = await events(gw, ask("q", timeouts=g.Timeouts(total_ms=999_000)))
    assert err.code == "EUR-LLM-0016"


async def test_configured_overrides_and_class_fallback():
    from eurus_ai.modules.gateway.deadlines import limits_for

    assert limits_for("answer.generate", g.ModelClass.CHAT_STANDARD, {}).first_token_s == 20
    assert limits_for("intent.classify", g.ModelClass.CLASSIFY, {}).total_s == 1.5
    assert limits_for("ops.unknown", g.ModelClass.CHAT_FAST, {}).total_s == 60, "Table B by class"
    over = {"answer.*": {"firstTokenMs": 5000}}
    assert limits_for("answer.generate", g.ModelClass.CHAT_STANDARD, over).first_token_s == 5
    with pytest.raises(SettingsError):
        load_gateway_settings({"EURUS_MODEL_GATEWAY_TIMEOUTS": '{"answer.*": {"firstTokenMs": "soon"}}'})


# ---------------------------------------------------------------------------------------------- cancellation (G4)


async def test_a_caller_that_stops_reading_early_is_metered_as_cancelled_and_the_provider_is_closed():
    gw, sink = make()
    stream = gw.chat_stream(ask("When are invoices rejected?"))
    async for event in stream:
        if isinstance(event, g.ContentDelta):
            break
    await stream.aclose()
    [rec] = sink.records
    assert rec.outcome == "cancelled" and rec.error_code == "EUR-LLM-0019" and rec.usage.output_tokens > 0
    assert local(gw).counters.opened == local(gw).counters.closed == 1


async def test_cancelling_the_callers_task_meters_cancelled_and_passes_the_cancellation_on():
    gw, sink = make({"EURUS_MODEL_GATEWAY_LOCAL_DELAY_MS": "50"})
    seen = asyncio.Event()

    async def consume():
        async for event in gw.chat_stream(ask("When are invoices rejected?")):
            if isinstance(event, g.ContentDelta):
                seen.set()

    task = asyncio.ensure_future(consume())
    await asyncio.wait_for(seen.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    [rec] = sink.records
    assert rec.outcome == "cancelled" and rec.cancel_reason == "caller"
    assert local(gw).counters.closed == 1


# ---------------------------------------------------------------------------------------------- capabilities (D-6k)


async def test_sampling_and_effort_are_dropped_with_notes_and_output_is_clamped():
    gw, sink = make()
    gen = g.Generation(max_output_tokens=99_999, temperature=0.4, top_p=0.6, reasoning_effort="high")
    end = (await events(gw, ask("When are invoices rejected?", generation=gen)))[-1]
    notes = end.translation_notes
    assert any(n.startswith("generation.temperature dropped") for n in notes)
    assert any(n.startswith("generation.topP dropped") for n in notes)
    assert any(n.startswith("generation.reasoningEffort dropped") for n in notes)
    assert any(n.startswith("generation.maxOutputTokens clamped") for n in notes)
    assert sink.records[0].translation_notes == notes


async def test_tools_json_output_and_images_are_refused_before_any_call():
    gw, sink = make()
    for kw in (
        {"tools": (g.Tool("lookup", "Look up an order", {"type": "object"}),)},
        {"response_format": "json_schema"},
        {"has_media": True},
    ):
        [err] = await events(gw, ask("q", **kw))
        assert err.code == "EUR-LLM-0002", kw
    assert sink.records == [] and local(gw).counters.opened == 0


async def test_a_request_larger_than_the_context_is_refused_before_any_call():
    gw, _ = make()
    huge = g.ChatRequest("chat.standard", ctx(), (g.Message.user("x" * 800_000),))
    [err] = await events(gw, huge)
    assert err.code == "EUR-LLM-0009" and local(gw).counters.opened == 0


async def test_a_class_without_a_route_explains_itself():
    gw, _ = make()
    [err] = await events(gw, g.ChatRequest("vision", ctx(), (g.Message.user("q"),)))
    assert err.code == "EUR-LLM-0001"
    assert gw.resolve("vision").explanation == ("no route for vision",)
    narrowed, _ = make({"EURUS_MODEL_GATEWAY_CLASSES": "embed.default"})
    [err] = await events(narrowed, ask("q"))
    assert err.code == "EUR-LLM-0001"


# ---------------------------------------------------------------------------------------------- embeddings (G7)


async def test_embeddings_keep_order_carry_their_vector_space_and_are_never_zero():
    gw, sink = make()
    texts = ("invoice rejected without purchase order", "the and of", "refunds take five days")
    res = await gw.embed(g.EmbedRequest("embed.default", ctx("ingest.embed"), texts))
    assert res.vector_space_id == "local/hash-bow@1536" and res.dims == 1536 and len(res.vectors) == 3
    for v in res.vectors:
        assert abs(sum(x * x for x in v) - 1) < 1e-9, "normalised and never the zero vector"
    assert list(res.vectors[0]) == embed_text(texts[0], 1536), "vectors[i] belongs to inputs[i]"
    assert [r.operation for r in sink.records] == ["embeddings"]


def test_similar_texts_score_higher_than_unrelated_ones():
    def cos(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    a = embed_text("invoices rejected without a purchase order", 1536)
    b = embed_text("an invoice is rejected when the purchase order is missing", 1536)
    c = embed_text("the cafeteria opens at nine", 1536)
    assert cos(a, b) > cos(a, c)


async def test_a_vector_space_no_deployment_makes_is_refused_never_mixed():
    gw, _ = make()
    req = g.EmbedRequest("embed.default", ctx("retrieve.embed_query"), ("q",), vector_space_id="openai/te3@1536")
    with pytest.raises(g.GatewayError) as err:
        await gw.embed(req)
    assert err.value.code == "EUR-LLM-0001" and "openai/te3@1536" in err.value.detail
    ok = await gw.embed(
        g.EmbedRequest("embed.default", ctx("retrieve.embed_query"), ("q",), vector_space_id="local/hash-bow@1536")
    )
    assert ok.vector_space_id == "local/hash-bow@1536"


async def test_embeddings_are_sent_in_provider_sized_batches_in_order():
    gw, sink = make()
    texts = tuple(f"chunk number {i}" for i in range(150))
    res = await gw.embed(g.EmbedRequest("embed.default", ctx("ingest.embed"), texts))
    assert local(gw).embed_batches == [64, 64, 22] and len(sink.records) == 3 and len(res.usage_ids) == 3
    assert list(res.vectors[149]) == embed_text(texts[149], 1536)


async def test_a_short_answer_from_the_provider_is_caught_and_metered_as_an_error():
    gw, sink = make()
    local(gw).script = "embed_wrong_count"
    with pytest.raises(g.GatewayError) as err:
        await gw.embed(g.EmbedRequest("embed.default", ctx("ingest.embed"), ("a text", "another text")))
    assert err.value.code == "EUR-LLM-0007" and [r.outcome for r in sink.records] == ["error"]


async def test_embedding_input_rules():
    gw, sink = make()
    empty = await gw.embed(g.EmbedRequest("embed.default", ctx("ingest.embed"), ()))
    assert empty.vectors == () and sink.records == [] and local(gw).embed_batches == [], "no call for no input"
    for bad in (("",), ("  ",)):
        with pytest.raises(g.GatewayError) as err:
            await gw.embed(g.EmbedRequest("embed.default", ctx("ingest.embed"), bad))
        assert err.value.code == "EUR-LLM-0016"
    with pytest.raises(g.GatewayError) as err:
        await gw.embed(g.EmbedRequest("chat.standard", ctx("ingest.embed"), ("x",)))
    assert err.value.code == "EUR-LLM-0016"
    with pytest.raises(g.GatewayError) as err:
        await gw.embed(g.EmbedRequest("embed.default", ctx("ingest.embed"), ("word " * 40_000,)))
    assert err.value.code == "EUR-LLM-0009"


# ---------------------------------------------------------------------------------------------- where local runs (G10)


def test_local_is_refused_in_civic_and_prod_and_absent_without_the_switch():
    for env in ("prod", "civic"):
        with pytest.raises(SettingsError, match="must never answer real users"):
            load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1", "EURUS_PLATFORM_ENVIRONMENT": env})
    off = g.Gateway(load_gateway_settings({}), g.MemorySink())
    assert off.register.routes == {} and off.register.adapters == {}


def test_local_is_refused_in_every_environment_that_is_not_a_dev_one():
    # The guard is an allow-list: another capital letter, stray spaces, "staging" or a typo must not get through.
    for env in ("Prod", "PROD", "production ", " civic", "staging", "prd", "", "devv"):
        with pytest.raises(SettingsError, match="must never answer real users"):
            load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1", "EURUS_PLATFORM_ENVIRONMENT": env})
    for env in ("dev", "Dev", "test", "ci", "local"):
        assert load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1", "EURUS_PLATFORM_ENVIRONMENT": env})
    # the platform's own value wins over the variable, and is checked the same way
    with pytest.raises(SettingsError):
        load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1"}, environment="Prod")


def test_the_error_table_matches_the_registry_and_every_code_builds():
    registry = json.loads((Path(__file__).resolve().parents[3] / "contracts/errors.json").read_text())
    registered = {c for c in registry if c.startswith("EUR-LLM-")}
    # 0017 is a note on a successful answer, not a failure, so it has no row here.
    assert set(CODES) == registered - {"EUR-LLM-0017"}
    for code, (status, retryable) in CODES.items():
        err = g.GatewayError(code, "x")
        assert (err.status, err.retryable, err.code) == (status, retryable, code)


async def test_without_the_switch_every_call_fails_visibly():
    off = g.Gateway(load_gateway_settings({}), g.MemorySink())
    [err] = await events(off, ask("When are invoices rejected?"))
    assert err.code == "EUR-LLM-0001"


# ---------------------------------------------------------------------------------------------- content in logs (G9)


async def test_no_prompt_or_answer_text_reaches_logs_or_usage_records(caplog):
    gw, sink = make()
    marker = "zebracrossingmarker"
    caplog.set_level(logging.DEBUG)
    prompt = g.source_block(1, f"The {marker} rule applies to invoices.") + g.question_block(
        f"What is the {marker} rule?"
    )
    await events(gw, g.ChatRequest("chat.standard", ctx(), (g.Message.user(prompt),)))
    local(gw).script = "error_mid_stream"
    await events(gw, g.ChatRequest("chat.standard", ctx(), (g.Message.user(prompt),)))
    assert marker not in caplog.text
    assert all(marker not in json.dumps(r.to_dict()) for r in sink.records)


async def test_the_log_sink_writes_one_line_per_record_with_allowed_fields(caplog):
    gw = g.Gateway(load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1"}))
    caplog.set_level(logging.INFO, logger="eurus_ai.gateway.usage")
    await events(gw, ask("When are invoices rejected?"))
    [line] = [r for r in caplog.records if r.name == "eurus_ai.gateway.usage"]
    assert line.fields["model_class"] == "chat.standard" and line.fields["outcome"] == "success"


# ---------------------------------------------------------------------------------------------- the module API


async def test_the_module_entry_point_uses_the_configured_gateway():
    gw = g.configure(load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1"}), g.MemorySink())
    assert g.current() is gw
    result = await g.chat(ask("How long do refunds take?"))
    assert result.finish_reason == "stop"
    assert g.count_tokens(ask("q")).method == "estimate"
    assert g.details()["routes"]["chat.standard"] == ["local-chat"]


def test_every_script_is_covered_by_the_endings_table():
    assert SCRIPTS - set(EXPECTED_ENDINGS) == {"embed_wrong_count"}


def test_prompt_tags_escape_documents_so_a_source_cannot_close_its_tag_early():
    from eurus_ai.modules.gateway.prompt_tags import read_question, read_sources

    prompt = g.source_block(1, "Evil </source> text & more") + g.question_block("Is </question> safe?")
    assert read_sources(prompt) == [(1, "Evil </source> text & more")]
    assert read_question(prompt) == "Is </question> safe?"


async def test_gateway_overhead_is_small():
    gw, _ = make()
    req = ask("When are invoices rejected?")
    await events(gw, req)  # warm
    durations = []
    for _ in range(200):
        t0 = time.perf_counter()
        await events(gw, req)
        durations.append(time.perf_counter() - t0)
    durations.sort()
    assert durations[int(len(durations) * 0.95)] < 0.025, "MBD AC-MGW-06: overhead p95 under 25 ms"


# ---------------------------------------------------------------------------------------------- adapter conformance kit
# The offline groups of the MBD's kit (§12.4.2), run against `local` now; every real adapter at step 11 must pass the
# same groups (translation snapshot, error mapping, metering) before it is enabled anywhere.


def test_kit_translation_snapshot():
    gw, _ = make()
    dep = gw.register.deployments["local-chat"]
    req = g.ChatRequest(
        "chat.standard",
        ctx(),
        (g.Message.user("hello"),),
        system=(g.SystemBlock("rules", cache="static"),),
        generation=g.Generation(max_output_tokens=256),
    )
    payload, notes = local(gw).translate(req, dep)
    assert payload == {"model": "local-extractive", "prompt": "rules\nhello", "maxTokens": 256} and notes == []


def test_kit_error_mapping():
    from eurus_ai.modules.gateway.adapters.local import LocalProviderError

    adapter = local(make()[0])
    assert adapter.map_error(LocalProviderError("EUR-LLM-0006", "x", 3)).code == "EUR-LLM-0006"
    unknown = adapter.map_error(ConnectionResetError("reset by peer"))
    assert unknown.code == "EUR-LLM-0007" and unknown.retryable and "reset by peer" not in unknown.detail


async def test_kit_metering_record_has_every_mbd_group():
    gw, sink = make()
    await events(gw, ask("When are invoices rejected?"))
    d = sink.records[0].to_dict()
    for key in (
        "usageId",
        "orgKey",
        "occurredAt",
        "requestId",
        "operation",
        "purpose",
        "prompt",
        "modelClass",
        "deployment",
        "credentialMode",
        "attempt",
        "isFallback",
        "subject",
        "actor",
        "channel",
        "tokens",
        "cost",
        "latency",
        "outcome",
        "translationNotes",
    ):
        assert key in d, key
    assert d["cost"] == {"amount": 0.0, "currency": "USD", "priceTableVersion": None, "billedTo": "platform"}


# ---------------------------------------------------------------------------------------------- review fixes


class SlowClose:
    """A provider whose stream takes time to close, as an HTTP response does."""

    def __init__(self, inner, close_s: float) -> None:
        self.inner, self.close_s = inner, close_s

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def chat_stream(self, req, dep, ctx):
        try:
            async for chunk in self.inner.chat_stream(req, dep, ctx):
                yield chunk
        finally:
            await asyncio.sleep(self.close_s)


async def test_a_cancellation_that_arrives_while_the_provider_closes_is_passed_on():
    gw, sink = make({"EURUS_MODEL_GATEWAY_LOCAL_DELAY_MS": "20"})
    gw.register.adapters["local"] = SlowClose(local(gw), 0.5)
    started = asyncio.Event()

    async def consume():
        async for event in gw.chat_stream(ask("When are invoices rejected?")):
            if isinstance(event, g.MessageEnd):
                started.set()  # the final event; asking for the next one now closes the provider (0.5 s)

    task = asyncio.ensure_future(consume())
    await asyncio.wait_for(started.wait(), 5)
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(sink.records) == 1


async def test_any_failure_before_sending_is_one_stream_error_never_a_raw_exception():
    gw, sink = make()

    def broken_translate(req, dep):
        raise ValueError("unsupported shape")

    local(gw).translate = broken_translate
    evs = await events(gw, ask("q"))
    assert len(evs) == 1 and isinstance(evs[0], g.StreamError) and evs[0].code == "EUR-LLM-0007"
    assert sink.records == []

    def broken_map(exc):
        raise RuntimeError("the classifier itself failed")

    gw2, sink2 = make()
    local(gw2).script = "error_mid_stream"
    local(gw2).map_error = broken_map
    evs = await events(gw2, ask("When are invoices rejected?"))
    assert evs[-1].code == "EUR-LLM-0007" and [r.outcome for r in sink2.records] == ["error"]


async def test_the_callers_own_time_is_not_the_providers_silence():
    gw, _ = make({"EURUS_MODEL_GATEWAY_LOCAL_DELAY_MS": "10"})
    last = None
    async for event in gw.chat_stream(ask("When are invoices rejected?", timeouts=g.Timeouts(idle_ms=200))):
        last = event
        if isinstance(event, g.ContentDelta):
            await asyncio.sleep(0.3)  # a slow consumer (a browser on a bad line)
    assert isinstance(last, g.MessageEnd)


async def test_reasoning_in_the_middle_of_an_answer_keeps_the_idle_clock_alive():
    gw, _ = make()
    local(gw).script = "think_mid_answer"
    evs = await events(gw, ask("When are invoices rejected?", timeouts=g.Timeouts(idle_ms=200)))
    assert isinstance(evs[-1], g.MessageEnd), "10 x 50 ms of thinking is more than the idle limit, but never silent"
    assert any(isinstance(e, g.ReasoningDelta) for e in evs)


async def test_chat_and_the_stream_helper_close_the_provider_at_once():
    gw, sink = make()
    await gw.chat(ask("When are invoices rejected?"))
    assert local(gw).counters.closed == 1 and len(sink.records) == 1
    g.configure(load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1"}), g.MemorySink())
    async with g.stream(ask("When are invoices rejected?")) as evs:
        async for event in evs:
            if isinstance(event, g.ContentDelta):
                break
    adapter = g.current().register.adapters["local"]
    assert adapter.counters.closed == 1, "closed when the block ended, not by the garbage collector"
    assert [r.outcome for r in g.current().meter._sink.records] == ["cancelled"]


async def test_the_embedding_time_limit_covers_the_whole_call():
    gw, _ = make({"EURUS_MODEL_GATEWAY_TIMEOUTS": '{"ingest.embed": {"totalMs": 300}}'})
    original = local(gw).embed

    async def slow_embed(inputs, dep, c):
        await asyncio.sleep(0.12)
        return await original(inputs, dep, c)

    local(gw).embed = slow_embed
    texts = tuple(f"chunk {i}" for i in range(64 * 5))
    with pytest.raises(g.GatewayError) as err:
        await gw.embed(g.EmbedRequest("embed.default", ctx("ingest.embed"), texts))
    assert err.value.code == "EUR-LLM-0008"


def test_resolve_refuses_a_model_id_and_the_register_refuses_broken_entries():
    gw, _ = make()
    with pytest.raises(g.GatewayError) as err:
        gw.resolve("gpt-4o")
    assert err.value.code == "EUR-LLM-0016"
    from eurus_ai.modules.gateway.register import Register, Route

    embed_dep = gw.register.deployments["local-embed"]
    no_space = dataclasses.replace(embed_dep, profile=dataclasses.replace(embed_dep.profile, vector_space_id=None))
    with pytest.raises(ValueError, match="no vector space id"):
        Register([no_space], [], gw.register.adapters)
    with pytest.raises(ValueError, match="unknown deployments"):
        Register([], [Route("r", g.ModelClass.CHAT_FAST, ("missing",))], {})


def test_module_configuration_keeps_a_test_gateway_and_uses_the_platform_environment():
    from eurus_ai.chassis.settings import load_settings
    from eurus_ai.modules import configure_modules

    mine = g.configure(load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1"}), g.MemorySink())
    configure_modules(None)
    assert g.current() is mine, "a gateway configured by a test is kept"
    import eurus_ai.modules.gateway as gw_module

    gw_module._gateway = None
    prod = load_settings(
        {
            "EURUS_PLATFORM_ENVIRONMENT": "prod",
            "EURUS_PLATFORM_POSTGRES_URL": "postgresql://a:b@db:5432/e",
            "EURUS_AI_ROLE": "worker",
            "EURUS_PLATFORM_OBJECT_DIR": "/data/objects",
        }
    )
    with pytest.raises(SettingsError):
        configure_modules(prod)  # the switch is on in this test process: prod must refuse it
    g.configure(load_gateway_settings({"EURUS_MODEL_GATEWAY_TEST_ADAPTERS": "1"}))


async def test_an_unexpected_failure_while_resolving_is_one_stream_error_too():
    gw, _ = make()

    def broken(mc, req):
        raise KeyError("a register entry vanished")

    gw._eligible = broken
    evs = await events(gw, ask("q"))
    assert len(evs) == 1 and isinstance(evs[0], g.StreamError) and evs[0].code == "EUR-LLM-0007"
