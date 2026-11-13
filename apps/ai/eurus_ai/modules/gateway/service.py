"""Routing and the two calls other modules use. Provider SDKs would be imported only here (and in sibling adapter
files of this module); the rest of the code base never sees them."""

import logging
import os
import time
from collections.abc import AsyncIterator

from eurus_ai.chassis.errors import Problem

from .local import LocalProvider
from .types import ChatDelta, EmbedResult, Message, ModelClass, Provider

log = logging.getLogger("eurus_ai.gateway")

_PROVIDERS: dict[str, Provider] = {"local": LocalProvider()}
# model class -> (provider, model). Slice 1 maps the classes the pipeline uses to the local provider.
_DEFAULT_CLASSES = (ModelClass.CHAT_STANDARD, ModelClass.CHAT_FAST, ModelClass.EMBED_DEFAULT)


def routes() -> dict[ModelClass, tuple[str, str]]:
    provider = os.environ.get("EURUS_MODEL_GATEWAY_PROVIDER", "local")
    return {c: (provider, f"{provider}-{c.value}") for c in _DEFAULT_CLASSES}


def _route(model_class: ModelClass) -> tuple[Provider, str]:
    try:
        provider_name, model = routes()[ModelClass(model_class)]
        return _PROVIDERS[provider_name], model
    except KeyError as exc:
        raise Problem(503, "EUR-LLM-1001", f"Model class '{model_class}' has no route") from exc


async def embed(model_class: ModelClass, texts: list[str]) -> EmbedResult:
    provider, model = _route(model_class)
    started = time.perf_counter()
    result = await provider.embed(model, texts)
    log.info(
        "usage class=%s model=%s input_tokens=%d latency_ms=%d",
        model_class,
        result.model,
        result.usage.input_tokens,
        (time.perf_counter() - started) * 1000,
    )
    return result


async def chat_stream(
    model_class: ModelClass, messages: list[Message], *, max_tokens: int = 1024
) -> AsyncIterator[ChatDelta]:
    provider, model = _route(model_class)
    started = time.perf_counter()
    async for delta in provider.chat_stream(model, messages, max_tokens):
        if delta.usage is not None:
            log.info(
                "usage class=%s model=%s input_tokens=%d output_tokens=%d latency_ms=%d",
                model_class,
                delta.model,
                delta.usage.input_tokens,
                delta.usage.output_tokens,
                (time.perf_counter() - started) * 1000,
            )
        yield delta
