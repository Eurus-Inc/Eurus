from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class ModelClass(StrEnum):
    """Callers ask for a class, never a model id."""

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


@dataclass(frozen=True)
class Message:
    role: str  # system | user | assistant
    content: str


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class EmbedResult:
    vectors: list[list[float]]
    model: str
    dimensions: int
    usage: Usage = field(default_factory=Usage)


@dataclass(frozen=True)
class ChatDelta:
    text: str = ""
    # Set only on the final delta.
    usage: Usage | None = None
    model: str | None = None


class Provider(Protocol):
    name: str

    async def embed(self, model: str, texts: list[str]) -> EmbedResult: ...

    def chat_stream(self, model: str, messages: list[Message], max_tokens: int) -> AsyncIterator[ChatDelta]: ...
