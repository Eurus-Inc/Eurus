"""The `local` provider: offline, deterministic, no keys (build plan step 6; MBD §12.4.3's `mock` role).

It exists so ingestion, retrieval and the orchestrator (steps 7 to 10), and later the evaluation baseline, can run and
be tested with no model provider and identical results every time. It is not a language model:

  embed: a hashed bag of words. Each word (lower case, stop-words dropped, plural folded) is hashed to a bucket and a
         sign. One tiny fixed component is always added, so even a text of only stop-words is never the zero vector
         (a zero vector has no direction: cosine similarity divides by zero). Then L2-normalised, so texts that share
         words score higher. One vector per input, always.
  chat:  extractive. It reads the numbered sources and the question with the shared tags (prompt_tags.py), streams
         the sentences that best match the question, each ending with its [n] marker, or a fixed "cannot answer".

It streams through the gateway's real runner, so time limits, Stop and metering behave exactly as with a real provider.
For failure tests it has SCRIPTS (rate limit, timeout, refusal, broken stream...), chosen per test in-process or by a
marker such as [[local:refusal]] in the question. The gateway only builds this adapter when the test switch is on.
"""

import asyncio
import hashlib
import math
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass

from ..errors import GatewayError
from ..estimate import estimate_input, estimate_tokens
from ..prompt_tags import read_question, read_sources
from ..types import (
    CallContext,
    CapabilityProfile,
    ChatRequest,
    Deployment,
    Refusal,
    Usage,
)
from .base import AdapterEmbedding, Chunk, DoneChunk, ReasoningChunk, TextChunk

NO_ANSWER = "I cannot answer this from the available sources."
STOPWORDS = frozenset(
    "a an and are as at be but by can do does for from had has have how i if in into is it its me my no not of on or "
    "our she so than that the their them then there these they this to was we were what when where which who why will "
    "with would you your".split()
)
_WORD = re.compile(r"[^\W_]+")
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_MARKER = re.compile(r"\[\[local:([a-z_]+)\]\]")
NEVER_ZERO = 1e-3  # added to component 0 before normalising

SCRIPTS = frozenset(
    {
        "refusal",
        "content_filter",
        "length",
        "reasoning",
        "think_mid_answer",
        "error_before_start",
        "error_mid_stream",
        "rate_limited",
        "slow_first_token",
        "stall",
        "embed_wrong_count",
    }
)

CHAT_PROFILE = CapabilityProfile(
    mode="chat",
    max_input_tokens=200_000,
    max_output_tokens=4_096,
    streaming=True,
    tools=False,
    structured_output="none",
    vision=False,
    sampling=False,  # deterministic: temperature and top_p are dropped with a translation note
    reasoning=False,
)


def embed_profile(dims: int) -> CapabilityProfile:
    return CapabilityProfile(
        mode="embedding",
        max_input_tokens=8_191,
        embedding_dims=dims,
        normalize=True,
        max_batch_items=64,
        max_batch_tokens=100_000,
        vector_space_id=f"local/hash-bow@{dims}",
    )


class LocalProviderError(Exception):
    """A scripted provider failure; map_error turns it into its catalogue code."""

    def __init__(self, code: str, detail: str, retry_after_seconds: int | None = None) -> None:
        super().__init__(detail)
        self.code = code
        self.retry_after_seconds = retry_after_seconds


def words(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in STOPWORDS:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def embed_text(text: str, dims: int) -> list[float]:
    vec = [0.0] * dims
    vec[0] = NEVER_ZERO
    for w in words(text):
        n = int.from_bytes(hashlib.blake2b(w.encode(), digest_size=8).digest(), "big")
        vec[n % dims] += 1.0 if (n >> 63) & 1 else -1.0
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec]


def extractive_answer(prompt: str) -> str:
    """The best two sentences from the sources, each with its [n] marker, in source order; or NO_ANSWER."""
    question = read_question(prompt)
    terms = set(words(question)) if question else set()
    scored: list[tuple[float, int, int, str]] = []
    for n, body in read_sources(prompt):
        for i, sentence in enumerate(s.strip() for s in _SENTENCE.split(body)):
            if len(sentence) < 8:
                continue
            overlap = len(terms & set(words(sentence)))
            if overlap:
                scored.append((overlap / math.sqrt(len(set(words(sentence))) or 1), n, i, sentence))
    if not scored:
        return NO_ANSWER
    best = sorted(scored, key=lambda s: (-s[0], s[1], s[2]))[:2]
    best.sort(key=lambda s: (s[1], s[2]))
    return " ".join(f"{s[3].rstrip('.')} [{s[1]}]." for s in best)


@dataclass
class StreamCounters:
    """For tests: how many provider streams were opened and closed (every opened stream must be closed once)."""

    opened: int = 0
    closed: int = 0


class LocalAdapter:
    adapter_id = "local"

    def __init__(self, dims: int = 1536, chunk_words: int = 1, delay_ms: int = 0) -> None:
        self.dims = dims
        self.chunk_words = chunk_words
        self.delay_s = delay_ms / 1000
        # A script set by an in-process test; None means "behave normally" (or obey a marker in the question).
        self.script: str | None = None
        self.counters = StreamCounters()
        # Every embedding batch the adapter was asked for, so tests can prove batching (Dify's test idea).
        self.embed_batches: list[int] = []

    # ------------------------------------------------------------------------------------------------- chat

    def _rendered(self, req: ChatRequest) -> str:
        return "\n".join([b.text for b in req.system] + [m.text for m in req.messages])

    def _script(self, req: ChatRequest) -> str | None:
        if self.script is not None:
            return self.script
        last_user = next((m.text for m in reversed(req.messages) if m.role == "user"), "")
        m = _MARKER.search(last_user)
        return m.group(1) if m and m.group(1) in SCRIPTS else None

    def translate(self, req: ChatRequest, dep: Deployment) -> tuple[dict, list[str]]:
        # The "provider payload" of local is the rendered prompt and the output limit. Generic drops (sampling,
        # reasoning effort) are already done by the capability check, so there is nothing adapter-specific to note.
        return {
            "model": dep.model_key,
            "prompt": self._rendered(req),
            "maxTokens": req.generation.max_output_tokens,
        }, []

    async def chat_stream(self, req: ChatRequest, dep: Deployment, ctx: CallContext) -> AsyncIterator[Chunk]:
        self.counters.opened += 1
        try:
            async for chunk in self._chat(req):
                yield chunk
        finally:
            self.counters.closed += 1

    async def _chat(self, req: ChatRequest) -> AsyncIterator[Chunk]:
        script = self._script(req)
        prompt = self._rendered(req)
        input_tokens = estimate_input(req)

        def usage(text: str) -> Usage:
            return Usage(input_tokens=input_tokens, output_tokens=estimate_tokens(text), estimated=True)

        if script == "error_before_start":
            raise LocalProviderError("EUR-LLM-0007", "scripted provider failure before the first token")
        if script == "rate_limited":
            raise LocalProviderError("EUR-LLM-0006", "scripted provider rate limit", retry_after_seconds=2)
        if script == "slow_first_token":
            await asyncio.sleep(3600)
        if script == "refusal":
            yield DoneChunk("refusal", Refusal(provider="local", category="test"), usage(""))
            return
        if script == "content_filter":
            yield DoneChunk("content_filter", None, usage(""))
            return
        if script == "reasoning":
            # Thinking that keeps the idle clock alive but never answers: only the first-token clock can stop it.
            while True:
                await asyncio.sleep(max(self.delay_s, 0.01))
                yield ReasoningChunk("thinking ")

        answer = extractive_answer(prompt)
        pieces = re.findall(r"\S+\s*", answer)
        sent = ""
        limit = 3 if script == "length" else len(pieces)
        for i in range(0, min(limit, len(pieces)), self.chunk_words):
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            text = "".join(pieces[i : i + self.chunk_words])
            sent += text
            yield TextChunk(text)
            if script == "think_mid_answer" and i == 0:
                # Thinks for a while after the first words, sending only reasoning: the idle clock must stay alive.
                for _ in range(10):
                    await asyncio.sleep(0.05)
                    yield ReasoningChunk("thinking ")
            if script == "error_mid_stream":
                raise LocalProviderError("EUR-LLM-0007", "scripted provider failure in the middle of an answer")
            if script == "stall":
                await asyncio.sleep(3600)
        yield DoneChunk("length" if script == "length" else "stop", None, usage(sent))

    # ------------------------------------------------------------------------------------------------- embeddings

    async def embed(self, inputs: Sequence[str], dep: Deployment, ctx: CallContext) -> AdapterEmbedding:
        self.embed_batches.append(len(inputs))
        vectors = [embed_text(t, self.dims) for t in inputs]
        if self.script == "embed_wrong_count" and vectors:
            vectors = vectors[:-1]
        return AdapterEmbedding(vectors, Usage(input_tokens=sum(estimate_tokens(t) for t in inputs), estimated=True))

    # ------------------------------------------------------------------------------------------------- errors

    def map_error(self, exc: BaseException) -> GatewayError:
        if isinstance(exc, LocalProviderError):
            return GatewayError(exc.code, str(exc), retry_after_seconds=exc.retry_after_seconds)
        return GatewayError("EUR-LLM-0007", f"local provider failed: {type(exc).__name__}")
