"""The gateway: the only way any module reaches a model (MBD §6.15, §12; rule G1).

For a call it:
  1. checks the request (EUR-LLM-0016 for anything malformed, never a 500);
  2. resolves the model class to a deployment through the register, checking capabilities (EUR-LLM-0001, 0002, 0009);
  3. runs ONE attempt through the adapter, with three time limits (deadlines.py), and turns the adapter's chunks into
     the public stream events;
  4. writes one usage record for the attempt, whatever happens (metering.py).

The stream contract (rule G3): every stream yields at most one MessageStart, then deltas, then exactly ONE final event,
MessageEnd or StreamError, and nothing after it. A problem found before anything was sent is a single StreamError too,
so callers have one way to handle every ending. A refusal or content filter is a MessageEnd (rule G6).

Cancellation (the caller cancels its task, presses Stop, or stops iterating early): the provider stream is closed under
a shield with a short limit, so the connection is released even while cancelling; the usage record says `cancelled`;
the cancellation is passed on, never swallowed.

Step 6 makes one attempt per call. Step 11 adds retries and failover in `_attempts`, only before the first answer text
(rule G8), and the stream type already has the Fallback event for it.
"""

import asyncio
import contextlib
import dataclasses
import re
import time
from collections.abc import AsyncIterator

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.logging import current_request_id

from .adapters.base import DoneChunk, ReasoningChunk, TextChunk
from .capability import check_chat
from .config import GatewaySettings
from .deadlines import Limits, limits_for
from .errors import GatewayError, invalid, no_route, not_capable, timed_out, too_large, unavailable
from .estimate import estimate_input, estimate_tokens
from .metering import LogSink, Meter, UsageSink, record_for
from .register import Register, build_register
from .types import (
    CHAT_CLASSES,
    EMBED_CLASSES,
    Attempt,
    CallContext,
    ChatRequest,
    ChatResult,
    ContentDelta,
    Deployment,
    EmbedRequest,
    EmbedResult,
    Latency,
    MessageEnd,
    MessageStart,
    ModelClass,
    ReasoningDelta,
    ResolvedChain,
    StreamError,
    StreamEvent,
    TokenCount,
    Usage,
)

_TOOL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
CLOSE_LIMIT_S = 2.0


def _class(value: ModelClass | str, allowed: frozenset[ModelClass], what: str) -> ModelClass:
    try:
        mc = ModelClass(value)
    except ValueError:
        raise invalid(f"unknown model class {value!r}; ask for a class, never a model id") from None
    if mc not in allowed:
        raise invalid(f"{mc.value} is not a {what} class")
    return mc


def _with_request_id(ctx: CallContext) -> CallContext:
    # The request id comes from the current request or job (step 5's log context) unless the caller set one.
    return ctx if ctx.request_id is not None else dataclasses.replace(ctx, request_id=current_request_id())


class Gateway:
    def __init__(self, settings: GatewaySettings, sink: UsageSink | None = None, register: Register | None = None):
        self.settings = settings
        self.register = register or build_register(settings)
        self.meter = Meter(sink or LogSink())

    # ------------------------------------------------------------------------------------------------- resolve

    def resolve(self, model_class: ModelClass | str, req: ChatRequest | None = None) -> ResolvedChain:
        """Which deployments would serve this class, in order, and why others were dropped (MBD §12.3.9)."""
        mc = _class(model_class, frozenset(ModelClass), "model")
        route = self.register.routes.get(mc)
        if route is None:
            return ResolvedChain(mc, None, (), (f"no route for {mc.value}",))
        chain, why = [], []
        for dep_id in route.deployment_ids:
            dep = self.register.deployments[dep_id]
            if dep.status != "enabled":
                why.append(f"{dep_id}: disabled")
                continue
            if req is not None:
                _, reason, _ = check_chat(req, dep)
                if reason is not None:
                    why.append(f"{dep_id}: {reason}")
                    continue
            chain.append(dep)
            why.append(f"{dep_id}: eligible")
        return ResolvedChain(mc, route.route_id, tuple(chain), tuple(why))

    # ------------------------------------------------------------------------------------------------- chat

    def _check_chat_request(self, req: ChatRequest) -> tuple[ModelClass, Limits]:
        mc = _class(req.model_class, CHAT_CLASSES, "chat")
        if not req.messages:
            raise invalid("a chat request needs at least one message")
        if req.messages[-1].role == "assistant":
            # "Prefill" (starting the model's answer for it) is refused by current Claude models; refuse it everywhere.
            raise invalid("the last message must not be an assistant message")
        if any(not _TOOL_NAME.fullmatch(t.name) for t in req.tools):
            raise invalid("tool names must be 1-64 letters, digits, _ or -")
        if req.generation.max_output_tokens < 1:
            raise invalid("generation.maxOutputTokens must be at least 1")
        limits = limits_for(req.context.purpose, mc, self.settings.timeout_overrides, req.timeouts)
        return mc, limits

    def _eligible(self, mc: ModelClass, req: ChatRequest) -> tuple[Deployment, list[str], int]:
        route = self.register.routes.get(mc)
        if route is None:
            raise no_route(f"no deployment serves {mc.value}")
        reasons = []
        for dep_id in route.deployment_ids:
            dep = self.register.deployments[dep_id]
            if dep.status != "enabled":
                continue
            notes, reason, output = check_chat(req, dep)
            if reason is None:
                return dep, notes, output
            reasons.append(reason)
        if "context_length" in reasons:
            raise too_large("the request is larger than every eligible model's context window")
        if reasons:
            raise not_capable("no eligible model supports what this request needs (tools, JSON output or images)")
        raise no_route(f"no enabled deployment serves {mc.value}")

    async def chat_stream(self, req: ChatRequest) -> AsyncIterator[StreamEvent]:
        """A streamed answer: deltas, then exactly one MessageEnd or StreamError (rule G3)."""
        try:
            mc, limits = self._check_chat_request(req)
            ctx = _with_request_id(req.context)
            dep, notes, output = self._eligible(mc, req)
        except Exception as exc:  # noqa: BLE001 - every problem found before sending is ONE StreamError (rule G3)
            # Nothing reached a provider, so there is no usage record (MBD §12.11: records are per attempt).
            yield _error_event(_as_gateway_error(exc), Usage(), None)
            return
        attempt = self._attempt(mc, dataclasses.replace(req, context=ctx), ctx, dep, notes, output, limits)
        try:
            async for event in attempt:
                yield event
        finally:
            # A caller that stops reading early closes THIS generator; closing the attempt too runs its cleanup now
            # (provider stream closed, usage metered as cancelled), not whenever the garbage collector gets to it.
            await attempt.aclose()

    async def _attempt(
        self,
        mc: ModelClass,
        req: ChatRequest,
        ctx: CallContext,
        dep: Deployment,
        notes: list[str],
        output: int,
        limits: Limits,
    ) -> AsyncIterator[StreamEvent]:
        adapter = self.register.adapter(dep)
        if output != req.generation.max_output_tokens:
            req = dataclasses.replace(req, generation=dataclasses.replace(req.generation, max_output_tokens=output))
        try:
            # Translating and opening are still "before sending": a failure here is one StreamError, no record.
            _, adapter_notes = adapter.translate(req, dep)
            stream = adapter.chat_stream(req, dep, ctx).__aiter__()
        except Exception as exc:  # noqa: BLE001
            yield _error_event(_as_gateway_error(exc, adapter), Usage(), None)
            return
        notes = notes + adapter_notes
        usage_id, message_id = uuid7(), uuid7()
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        total_deadline = t0 + limits.total_s
        first_deadline = t0 + limits.first_token_s if limits.first_token_s is not None else None
        started = answered = False
        ttft_ms: int | None = None
        sent: list[str] = []
        recorded = False
        input_estimate = estimate_input(req)

        def partial_usage() -> Usage:
            return Usage(input_tokens=input_estimate, output_tokens=estimate_tokens("".join(sent)), estimated=True)

        def write(outcome: str, usage: Usage, **extra) -> None:
            nonlocal recorded
            if recorded:
                return
            recorded = True
            self.meter.write(
                record_for(
                    usage_id=usage_id,
                    ctx=ctx,
                    operation="chat",
                    model_class=mc,
                    dep=dep,
                    attempt=1,
                    usage=usage,
                    total_ms=round((loop.time() - t0) * 1000),
                    ttft_ms=ttft_ms,
                    outcome=outcome,  # type: ignore[arg-type]
                    translation_notes=tuple(notes),
                    **extra,
                )
            )

        def attempts(outcome: str) -> tuple[Attempt, ...]:
            return (Attempt(dep.deployment_id, outcome, round((loop.time() - t0) * 1000)),)  # type: ignore[arg-type]

        try:
            while True:
                bounds = [("total", total_deadline)]
                if not answered and first_deadline is not None:
                    bounds.append(("first-token", first_deadline))
                if limits.idle_s is not None and answered:
                    # From the moment we start waiting: time the CALLER spends on the previous event (sending it to a
                    # browser, saving it) is not the provider's silence.
                    bounds.append(("idle", loop.time() + limits.idle_s))
                clock, deadline = min(bounds, key=lambda b: b[1])
                try:
                    async with asyncio.timeout_at(deadline):
                        chunk = await anext(stream)
                except TimeoutError:
                    err = timed_out(clock)
                    write("timeout", partial_usage(), error_code=err.code, deadline=clock)
                    yield _error_event(err, partial_usage(), usage_id)
                    return
                except StopAsyncIteration:
                    err = unavailable("the provider ended the answer without finishing it")
                    write("error", partial_usage(), error_code=err.code)
                    yield _error_event(err, partial_usage(), usage_id)
                    return
                arrived = loop.time()
                if not started:
                    started = True
                    yield MessageStart(message_id, dep.deployment_id, dep.provider_id, dep.model_key)
                if isinstance(chunk, TextChunk):
                    if not answered:
                        answered = True
                        ttft_ms = round((arrived - t0) * 1000)
                    sent.append(chunk.text)
                    yield ContentDelta(0, chunk.text)
                elif isinstance(chunk, ReasoningChunk):
                    yield ReasoningDelta(0, chunk.text)
                elif isinstance(chunk, DoneChunk):
                    usage = chunk.usage or partial_usage()
                    write("success", usage, finish_reason=chunk.finish_reason)
                    total_ms = round((loop.time() - t0) * 1000)
                    yield MessageEnd(
                        finish_reason=chunk.finish_reason,
                        refusal=chunk.refusal,
                        usage=usage,
                        latency=Latency(total_ms, ttft_ms),
                        translation_notes=tuple(notes),
                        usage_id=usage_id,
                        attempts=attempts("success"),
                    )
                    return
        except (asyncio.CancelledError, GeneratorExit):
            write("cancelled", partial_usage(), error_code="EUR-LLM-0019", cancel_reason="caller")
            raise
        except Exception as exc:  # noqa: BLE001 - a provider failure: classify it, end the stream with an error
            err = _as_gateway_error(exc, adapter)
            write("error", partial_usage(), error_code=err.code)
            yield _error_event(err, partial_usage(), usage_id)
        finally:
            # Release the provider connection, even while a cancellation is in progress (shielded, bounded). A
            # cancellation that arrives DURING the close is kept and passed on afterwards: it is never swallowed.
            cancelled: BaseException | None = None
            try:
                await asyncio.wait_for(asyncio.shield(stream.aclose()), CLOSE_LIMIT_S)
            except asyncio.CancelledError as exc:
                cancelled = exc
            except Exception:  # noqa: BLE001 - a close that fails or takes too long must not hide the real ending
                pass
            write("cancelled", partial_usage(), error_code="EUR-LLM-0019", cancel_reason="caller")
            if cancelled is not None:
                raise cancelled

    async def chat(self, req: ChatRequest) -> ChatResult:
        """The same call as chat_stream, collected (D-6n). Raises GatewayError if the stream ended with an error."""
        text: list[str] = []
        deployment_id = ""
        # aclosing: returning from inside the loop closes the stream NOW (provider released, record written), not
        # whenever the garbage collector finalises the generator.
        async with contextlib.aclosing(self.chat_stream(req)) as events:
            async for event in events:
                if isinstance(event, MessageStart):
                    deployment_id = event.deployment_id
                elif isinstance(event, ContentDelta):
                    text.append(event.text)
                elif isinstance(event, MessageEnd):
                    return ChatResult(
                        text="".join(text),
                        finish_reason=event.finish_reason,
                        refusal=event.refusal,
                        usage=event.usage,
                        latency=event.latency,
                        translation_notes=event.translation_notes,
                        usage_id=event.usage_id,
                        deployment_id=deployment_id,
                        attempts=event.attempts,
                    )
                elif isinstance(event, StreamError):
                    raise GatewayError(event.code, event.detail, retry_after_seconds=event.retry_after_seconds)
        raise unavailable("the stream ended without a final event")  # cannot happen: rule G3

    # ------------------------------------------------------------------------------------------------- embeddings

    async def embed(self, req: EmbedRequest) -> EmbedResult:
        """Vectors in input order, all from one vector space (rule G7). Raises GatewayError on failure."""
        mc = _class(req.model_class, EMBED_CLASSES, "embedding")
        if any(not isinstance(t, str) or not t.strip() for t in req.inputs):
            raise invalid("every embedding input must be non-empty text")
        ctx = _with_request_id(req.context)
        dep = self._embed_deployment(mc, req.vector_space_id)
        p = dep.profile
        space = p.vector_space_id  # every embedding deployment has one (checked when the register is built)
        if not req.inputs:
            return EmbedResult(space, p.embedding_dims, (), Usage(), dep.deployment_id, ())
        sizes = [estimate_tokens(t) for t in req.inputs]
        if max(sizes) > p.max_input_tokens:
            raise too_large(f"an input is longer than the model accepts ({p.max_input_tokens} tokens)")
        limits = limits_for(ctx.purpose, mc, self.settings.timeout_overrides)
        adapter = self.register.adapter(dep)

        vectors: list[tuple[float, ...]] = []
        usage_ids: list[str] = []
        total_in = 0
        # One deadline for the whole call, across all its batches ("total" means the whole call, deadlines.py).
        call_deadline = asyncio.get_running_loop().time() + limits.total_s
        for batch in _batches(list(req.inputs), sizes, p.max_batch_items, p.max_batch_tokens):
            usage_id = uuid7()
            t0 = time.monotonic()
            outcome, code, deadline, usage = (
                "error",
                None,
                None,
                Usage(sum(estimate_tokens(t) for t in batch), estimated=True),
            )
            try:
                async with asyncio.timeout_at(call_deadline):
                    res = await adapter.embed(batch, dep, ctx)
                usage = res.usage or usage
                if len(res.vectors) != len(batch):
                    # A provider that drops one input would shift every later vector onto the wrong chunk.
                    raise unavailable(f"the model returned {len(res.vectors)} vectors for {len(batch)} inputs")
                if any(len(v) != p.embedding_dims for v in res.vectors):
                    raise unavailable("the model returned vectors of the wrong size for its vector space")
                vectors.extend(tuple(v) for v in res.vectors)
                total_in += usage.input_tokens
                outcome = "success"
            except TimeoutError:
                outcome, deadline = "timeout", "total"
                err = timed_out("total")
                code = err.code
                raise err from None
            except GatewayError as err:
                code = err.code
                raise
            except asyncio.CancelledError:
                outcome, code = "cancelled", "EUR-LLM-0019"
                raise
            except Exception as exc:  # noqa: BLE001
                err = _as_gateway_error(exc, adapter)
                code = err.code
                raise err from None
            finally:
                self.meter.write(
                    record_for(
                        usage_id=usage_id,
                        ctx=ctx,
                        operation="embeddings",
                        model_class=mc,
                        dep=dep,
                        attempt=1,
                        usage=usage,
                        total_ms=round((time.monotonic() - t0) * 1000),
                        ttft_ms=None,
                        outcome=outcome,  # type: ignore[arg-type]
                        error_code=code,
                        deadline=deadline,
                        cancel_reason="caller" if outcome == "cancelled" else None,
                    )
                )
                usage_ids.append(usage_id)
        return EmbedResult(
            space,
            p.embedding_dims,
            tuple(vectors),
            Usage(total_in, estimated=True),
            dep.deployment_id,
            tuple(usage_ids),
        )

    def _embed_deployment(self, mc: ModelClass, vector_space_id: str | None) -> Deployment:
        route = self.register.routes.get(mc)
        if route is None:
            raise no_route(f"no deployment serves {mc.value}")
        for dep_id in route.deployment_ids:
            dep = self.register.deployments[dep_id]
            if dep.status == "enabled" and (vector_space_id is None or dep.profile.vector_space_id == vector_space_id):
                return dep
        # Never vectors of another space (MBD ADR-257, AC-LLM-14): mixing them silently ruins search.
        raise no_route(f"no deployment produces vector space {vector_space_id}")

    # ------------------------------------------------------------------------------------------------- tokens

    def count_tokens(self, req: ChatRequest) -> TokenCount:
        mc = _class(req.model_class, CHAT_CLASSES, "chat")
        chain = self.resolve(mc).chain
        return TokenCount(estimate_input(req), "estimate", chain[0].deployment_id if chain else None)


def _as_gateway_error(exc: BaseException, adapter=None) -> GatewayError:
    """Any failure as a catalogue error. An adapter classifies its own provider's errors; if even that fails, 0007."""
    if isinstance(exc, GatewayError):
        return exc
    if adapter is not None:
        try:
            return adapter.map_error(exc)
        except Exception:  # noqa: BLE001
            pass
    if isinstance(exc, ValueError | TypeError):
        return invalid(f"the request could not be prepared for the model ({type(exc).__name__})")
    return unavailable(f"the model call failed ({type(exc).__name__})")


def _error_event(err: GatewayError, usage: Usage, usage_id: str | None) -> StreamError:
    return StreamError(
        code=err.code,
        status=err.status,
        detail=err.detail,
        retryable=err.retryable,
        usage=usage,
        usage_id=usage_id,
        retry_after_seconds=err.retry_after_seconds,
    )


def _batches(inputs: list[str], sizes: list[int], max_items: int, max_tokens: int) -> list[list[str]]:
    """Provider-sized batches, in order (MBD §12.3.5): at most max_items inputs and max_tokens estimated tokens each."""
    batches: list[list[str]] = []
    current: list[str] = []
    tokens = 0
    for text, size in zip(inputs, sizes, strict=True):
        if current and ((max_items and len(current) >= max_items) or (max_tokens and tokens + size > max_tokens)):
            batches.append(current)
            current, tokens = [], 0
        current.append(text)
        tokens += size
    if current:
        batches.append(current)
    return batches
