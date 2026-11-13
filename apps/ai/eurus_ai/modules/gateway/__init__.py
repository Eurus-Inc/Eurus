"""Model register, routing by model class, provider adapters.

The only module that talks to a model. Other modules import from here: `embed`, `chat_stream`, `ModelClass`.
Specification: MBD §6.15, §12 (slice: specs/gateway.md).
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router
from .service import chat_stream, embed
from .types import ChatDelta, EmbedResult, Message, ModelClass, Usage

info = ModuleInfo(
    name="gateway",
    mbd_service="eurus-model-gateway",
    prefixes=["/internal/v1/llm", "/api/v1/models"],
    spec="MBD §6.15, §12",
    status="in_progress",
)

__all__ = ["ChatDelta", "EmbedResult", "Message", "ModelClass", "Usage", "chat_stream", "embed", "info", "router"]
