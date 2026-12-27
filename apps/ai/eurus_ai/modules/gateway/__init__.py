"""The model gateway: the only way any module reaches a model (MBD §6.15, §12; decision 0016).

Public entry point. Other modules import only from here, and ask for a model CLASS, never a model id:

    from eurus_ai.modules import gateway
    async for event in gateway.chat_stream(gateway.ChatRequest(...)):   # MessageStart, ContentDelta..., then one
        ...                                                                # MessageEnd or StreamError
    result = await gateway.chat(request)                                   # the same, collected
    vectors = await gateway.embed(gateway.EmbedRequest(...))

`configure()` builds the gateway once at start-up from its settings (main.py and the worker call it through
`configure_modules`). It refuses to start the offline `local` provider in civic or prod.
Specification: specs/gateway.md.
"""

import contextlib

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router
from .config import GatewaySettings, load_gateway_settings
from .errors import GatewayError
from .gateway import Gateway
from .metering import MemorySink, UsageRecord, UsageSink
from .prompt_tags import QUESTION_TAG, SOURCE_TAG, question_block, source_block
from .types import (
    Attempt,
    CallContext,
    CapabilityProfile,
    ChatRequest,
    ChatResult,
    ContentDelta,
    EmbedRequest,
    EmbedResult,
    Fallback,
    Generation,
    Latency,
    Message,
    MessageEnd,
    MessageStart,
    ModelClass,
    ReasoningDelta,
    Refusal,
    ResolvedChain,
    StreamError,
    StreamEvent,
    SystemBlock,
    Timeouts,
    TokenCount,
    Tool,
    ToolCallDelta,
    ToolCallEnd,
    ToolCallStart,
    Usage,
)

info = ModuleInfo(
    name="gateway",
    mbd_service="eurus-model-gateway",
    prefixes=["/internal/v1/llm", "/api/v1/models"],
    spec="MBD §6.15, §12",
    status="in_progress",
)

_gateway: Gateway | None = None


def configure(
    settings: GatewaySettings | None = None, sink: UsageSink | None = None, *, environment: str | None = None
) -> Gateway:
    """Builds the process's gateway. Raises SettingsError on a bad or forbidden configuration (fail closed)."""
    global _gateway
    _gateway = Gateway(settings or load_gateway_settings(environment=environment), sink)
    return _gateway


def configure_module(platform_settings=None) -> None:
    """Start-up hook (modules/__init__.py): builds the gateway once, refusing `local` in civic and prod. A gateway a
    test already configured (for example with a MemorySink) is kept."""
    if _gateway is None:
        configure(environment=getattr(platform_settings, "environment", None))


@contextlib.asynccontextmanager
async def stream(req: ChatRequest):
    """`async with gateway.stream(req) as events:` closes the stream when the block ends, even after a `break`.

    A plain `async for ... break` over chat_stream leaves the generator open until the garbage collector finalises it
    (Python does not close async generators on break), so the provider connection and the usage record would wait.
    """
    async with contextlib.aclosing(chat_stream(req)) as events:
        yield events


def current() -> Gateway:
    if _gateway is None:
        raise RuntimeError("the model gateway is not configured (configure_modules was not called)")
    return _gateway


def chat_stream(req: ChatRequest):
    return current().chat_stream(req)


async def chat(req: ChatRequest) -> ChatResult:
    return await current().chat(req)


async def embed(req: EmbedRequest) -> EmbedResult:
    return await current().embed(req)


def count_tokens(req: ChatRequest) -> TokenCount:
    return current().count_tokens(req)


def resolve(model_class: ModelClass | str, req: ChatRequest | None = None) -> ResolvedChain:
    return current().resolve(model_class, req)


def details() -> dict:
    """For the platform-only readiness details: the routes of each class (a missing route is visible at once)."""
    if _gateway is None:
        return {"configured": False}
    return {"configured": True, "testAdapters": _gateway.settings.test_adapters, "routes": _gateway.register.describe()}


__all__ = [
    "Attempt",
    "CallContext",
    "CapabilityProfile",
    "ChatRequest",
    "ChatResult",
    "ContentDelta",
    "EmbedRequest",
    "EmbedResult",
    "Fallback",
    "Gateway",
    "GatewayError",
    "GatewaySettings",
    "Generation",
    "Latency",
    "MemorySink",
    "Message",
    "MessageEnd",
    "MessageStart",
    "ModelClass",
    "QUESTION_TAG",
    "ReasoningDelta",
    "Refusal",
    "ResolvedChain",
    "SOURCE_TAG",
    "StreamError",
    "StreamEvent",
    "SystemBlock",
    "Timeouts",
    "TokenCount",
    "Tool",
    "ToolCallDelta",
    "ToolCallEnd",
    "ToolCallStart",
    "Usage",
    "UsageRecord",
    "UsageSink",
    "chat",
    "chat_stream",
    "configure",
    "configure_module",
    "stream",
    "count_tokens",
    "current",
    "details",
    "embed",
    "info",
    "load_gateway_settings",
    "question_block",
    "resolve",
    "router",
    "source_block",
]
