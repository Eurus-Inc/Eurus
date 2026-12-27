"""The adapter interface (MBD §12.4.1, ADR-251): the part step 6 uses. Step 11 adds count_tokens, verify, batches.

An adapter speaks a small, provider-neutral "chunk" language to the gateway's runner, which turns chunks into the public
stream events, applies the time limits and writes the usage record. So every adapter (and the fake one) goes through the
same wrapper, time limits and metering: the lesson of LiteLLM's mock responses, which use the real stream path.
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol

from ..errors import GatewayError
from ..types import CallContext, ChatRequest, Deployment, FinishReason, Refusal, Usage


@dataclass(frozen=True, slots=True)
class TextChunk:
    text: str


@dataclass(frozen=True, slots=True)
class ReasoningChunk:
    text: str


@dataclass(frozen=True, slots=True)
class DoneChunk:
    """The provider finished. `usage` is None when the provider reported no counts (the runner then estimates)."""

    finish_reason: FinishReason
    refusal: Refusal | None = None
    usage: Usage | None = None


Chunk = TextChunk | ReasoningChunk | DoneChunk


@dataclass(frozen=True, slots=True)
class AdapterEmbedding:
    vectors: list[list[float]]
    usage: Usage | None = None


class ProviderAdapter(Protocol):
    adapter_id: str

    def translate(self, req: ChatRequest, dep: Deployment) -> tuple[dict, list[str]]:
        """The provider payload and its translation notes. A pure function, snapshot-tested (MBD §12.4.2)."""
        ...

    def chat_stream(self, req: ChatRequest, dep: Deployment, ctx: CallContext) -> AsyncIterator[Chunk]:
        """Chunks of one answer, ending with exactly one DoneChunk, or an exception (mapped by map_error)."""
        ...

    async def embed(self, inputs: Sequence[str], dep: Deployment, ctx: CallContext) -> AdapterEmbedding: ...

    def map_error(self, exc: BaseException) -> GatewayError:
        """Classify a provider failure into a catalogue code: retryable (429, 5xx, timeouts) or terminal."""
        ...
