"""The gateway's vocabulary: what callers send, what they get back, and what the gateway records.

Names follow the MBD's internal LLM API ("ELA v1", MBD §12.3) one to one, in Python spelling, so the HTTP routes that
come later are a thin layer over these types (decision 0016, D-6a). Every type is frozen: a request cannot be changed
after the gateway has checked it.

Nothing here names a provider or a model id. Callers ask for a model CLASS (rule G1).
"""

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from eurus_ai.chassis.ids import is_uuid
from eurus_ai.chassis.tenant import TenantContext


class ModelClass(StrEnum):
    """What a caller asks for (MBD ADR-016). The register decides which model serves it."""

    CHAT_FRONTIER = "chat.frontier"
    CHAT_STANDARD = "chat.standard"
    CHAT_FAST = "chat.fast"
    REASONING = "reasoning"
    VISION = "vision"
    JUDGE = "judge"
    CLASSIFY = "classify"
    EMBED_DEFAULT = "embed.default"
    EMBED_MULTILINGUAL = "embed.multilingual"
    RERANK_DEFAULT = "rerank.default"
    OCR = "ocr"


CHAT_CLASSES = frozenset(
    {
        ModelClass.CHAT_FRONTIER,
        ModelClass.CHAT_STANDARD,
        ModelClass.CHAT_FAST,
        ModelClass.REASONING,
        ModelClass.VISION,
        ModelClass.JUDGE,
        ModelClass.CLASSIFY,
    }
)
EMBED_CLASSES = frozenset({ModelClass.EMBED_DEFAULT, ModelClass.EMBED_MULTILINGUAL})

# A purpose is a dotted name such as "answer.generate" or "ingest.embed": it chooses the time limits and explains the
# call in usage records. Never free text, so it can never carry a user's words into a log.
_PURPOSE = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+")
Priority = Literal["interactive", "agent", "background"]


@dataclass(frozen=True, slots=True)
class CallContext:
    """Who a call is for and why (MBD §12.3.2 `context`; rule G2). Required on every call.

    The tenant comes from the caller's TenantContext (built from a token or an event, step 5), never from a field a
    client filled in. The ids explain the call in usage records and analytics; all are optional.
    """

    tenant: TenantContext
    purpose: str
    request_id: str | None = None
    prompt_id: str | None = None
    prompt_version: int | None = None
    assistant_id: str | None = None
    dataset_ids: tuple[str, ...] = ()
    domain_id: str | None = None
    conversation_id: str | None = None
    turn_id: str | None = None
    session_no: int | None = None
    run_id: str | None = None
    workflow_id: str | None = None
    ingestion_job_id: str | None = None
    eval_run_id: str | None = None
    channel: str = "api"
    priority: Priority = "interactive"

    def __post_init__(self) -> None:
        if not isinstance(self.tenant, TenantContext):
            raise TypeError("CallContext.tenant must be a TenantContext")
        if not isinstance(self.purpose, str) or not _PURPOSE.fullmatch(self.purpose):
            raise ValueError(f"purpose must be a dotted name such as answer.generate (got {self.purpose!r})")
        ids = [self.assistant_id, self.domain_id, self.conversation_id, self.turn_id, self.run_id, self.workflow_id]
        ids += [self.ingestion_job_id, self.eval_run_id, *self.dataset_ids]
        for value in ids:
            if value is not None and not is_uuid(value):
                raise ValueError(f"context ids must be UUIDs (got {value!r})")


# ------------------------------------------------------------------------------------------------------------ chat


@dataclass(frozen=True, slots=True)
class SystemBlock:
    """One system prompt block. `static` blocks are the stable prompt layers a provider may cache (MBD §12.12)."""

    text: str
    cache: Literal["static", "none"] = "none"


@dataclass(frozen=True, slots=True)
class Message:
    role: Literal["user", "assistant"]
    text: str

    @classmethod
    def user(cls, text: str) -> "Message":
        return cls("user", text)

    @classmethod
    def assistant(cls, text: str) -> "Message":
        return cls("assistant", text)


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    input_schema: dict


@dataclass(frozen=True, slots=True)
class Generation:
    """Generation settings (MBD §12.3.2). None means "the provider's default"."""

    max_output_tokens: int = 1024
    temperature: float | None = None
    top_p: float | None = None
    stop: tuple[str, ...] = ()
    reasoning_effort: Literal["auto", "minimal", "low", "medium", "high", "max"] = "auto"
    seed: int | None = None


@dataclass(frozen=True, slots=True)
class Timeouts:
    """A caller's own time limits. They may only be LOWER than the purpose's limits (section 9.3 of the design)."""

    first_token_ms: int | None = None
    idle_ms: int | None = None
    total_ms: int | None = None


@dataclass(frozen=True, slots=True)
class ChatRequest:
    model_class: ModelClass | str
    context: CallContext
    messages: tuple[Message, ...]
    system: tuple[SystemBlock, ...] = ()
    tools: tuple[Tool, ...] = ()
    response_format: Literal["text", "json_schema"] = "text"
    # Non-text inputs (image or document parts) are only possible with the vision class, from step 11.
    has_media: bool = False
    generation: Generation = field(default_factory=Generation)
    timeouts: Timeouts = field(default_factory=Timeouts)
    metadata: tuple[tuple[str, str], ...] = ()


FinishReason = Literal["stop", "length", "tool_calls", "refusal", "content_filter", "error"]


@dataclass(frozen=True, slots=True)
class Refusal:
    """Why a model declined (MBD §12.6.5). A refusal is an outcome, not an error (rule G6)."""

    provider: str
    category: str | None = None
    explanation: str | None = None


@dataclass(frozen=True, slots=True)
class Usage:
    """Token counts of one call. `estimated` is True when the provider gave no count and the gateway estimated it."""

    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    estimated: bool = False


@dataclass(frozen=True, slots=True)
class Latency:
    total_ms: int
    ttft_ms: int | None


@dataclass(frozen=True, slots=True)
class Attempt:
    deployment_id: str
    outcome: Literal["success", "error", "timeout", "cancelled"]
    ms: int


# ----------------------------------------------------------------------------------------------- stream events
# MBD §12.3.2.2. Every stream ends with exactly ONE final event, MessageEnd or StreamError, and nothing after it
# (rule G3). `type` is the event name the SSE layer (step 9) will send.


@dataclass(frozen=True, slots=True)
class MessageStart:
    id: str
    deployment_id: str
    provider: str
    model: str
    type: str = "message.start"


@dataclass(frozen=True, slots=True)
class ContentDelta:
    index: int
    text: str
    type: str = "content.delta"


@dataclass(frozen=True, slots=True)
class ReasoningDelta:
    index: int
    text: str
    type: str = "reasoning.delta"


@dataclass(frozen=True, slots=True)
class ToolCallStart:
    index: int
    id: str
    name: str
    type: str = "tool_call.start"


@dataclass(frozen=True, slots=True)
class ToolCallDelta:
    index: int
    arguments_delta: str
    type: str = "tool_call.delta"


@dataclass(frozen=True, slots=True)
class ToolCallEnd:
    index: int
    id: str
    name: str
    arguments: dict
    type: str = "tool_call.end"


@dataclass(frozen=True, slots=True)
class Fallback:
    """Step 11: a failover before the first token (rule G8). Defined now so the stream type does not change later."""

    from_deployment_id: str
    to_deployment_id: str
    reason: str
    discard_partial: bool
    type: str = "fallback"


@dataclass(frozen=True, slots=True)
class MessageEnd:
    finish_reason: FinishReason
    refusal: Refusal | None
    usage: Usage
    latency: Latency
    translation_notes: tuple[str, ...]
    usage_id: str
    attempts: tuple[Attempt, ...]
    cost_amount: float = 0.0
    type: str = "message.end"


@dataclass(frozen=True, slots=True)
class StreamError:
    code: str
    status: int
    detail: str
    retryable: bool
    usage: Usage
    usage_id: str | None
    retry_after_seconds: int | None = None
    type: str = "error"


StreamEvent = (
    MessageStart
    | ContentDelta
    | ReasoningDelta
    | ToolCallStart
    | ToolCallDelta
    | ToolCallEnd
    | Fallback
    | MessageEnd
    | StreamError
)


@dataclass(frozen=True, slots=True)
class ChatResult:
    """`chat()`'s answer: the same call as `chat_stream`, collected (decision D-6n)."""

    text: str
    finish_reason: FinishReason
    refusal: Refusal | None
    usage: Usage
    latency: Latency
    translation_notes: tuple[str, ...]
    usage_id: str
    deployment_id: str
    attempts: tuple[Attempt, ...]


# ----------------------------------------------------------------------------------------------------- embeddings


@dataclass(frozen=True, slots=True)
class EmbedRequest:
    model_class: ModelClass | str
    context: CallContext
    inputs: tuple[str, ...]
    input_type: Literal["document", "query"] = "document"
    # The dataset's locked vector space (MBD ADR-257). None on a dataset's first ingestion: the result says which.
    vector_space_id: str | None = None


@dataclass(frozen=True, slots=True)
class EmbedResult:
    vector_space_id: str
    dims: int
    vectors: tuple[tuple[float, ...], ...]  # vectors[i] belongs to inputs[i]
    usage: Usage
    deployment_id: str
    usage_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class TokenCount:
    input_tokens: int
    method: Literal["provider", "tokenizer", "estimate"]
    deployment_id: str | None


# ---------------------------------------------------------------------------------------------------- the register


@dataclass(frozen=True, slots=True)
class CapabilityProfile:
    """What a deployment can do (MBD §12.5). Field names follow the usual model catalogues (context, output, tools)."""

    mode: Literal["chat", "embedding"]
    max_input_tokens: int
    max_output_tokens: int = 0
    streaming: bool = True
    tools: bool = False
    structured_output: Literal["none", "prompted", "native"] = "none"
    vision: bool = False
    sampling: bool = True
    reasoning: bool = False
    prompt_cache: bool = False
    embedding_dims: int = 0
    normalize: bool = True
    max_batch_items: int = 0
    max_batch_tokens: int = 0
    vector_space_id: str | None = None


@dataclass(frozen=True, slots=True)
class Deployment:
    """One concrete model at one provider and place (MBD §12.7.1, the fields step 6 uses)."""

    deployment_id: str
    provider_id: str
    adapter_id: str
    model_key: str
    region: str
    data_boundary: str
    profile: CapabilityProfile
    status: Literal["enabled", "disabled"] = "enabled"


@dataclass(frozen=True, slots=True)
class ResolvedChain:
    """`resolve()`'s answer: the deployments to try, in order, and why others were dropped (MBD §12.3.9)."""

    model_class: ModelClass
    route_id: str | None
    chain: tuple[Deployment, ...]
    explanation: tuple[str, ...]
