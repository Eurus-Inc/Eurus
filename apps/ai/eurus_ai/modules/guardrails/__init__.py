"""Personal-data redaction, injection defence, moderation, topic policies, groundedness.

Public entry point of the guardrails module. Other modules import only from here.
Specification: MBD §6.16, §15.2.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="guardrails",
    mbd_service="eurus-guardrails-service",
    prefixes=["/internal/v1/guard"],
    spec="MBD §6.16, §15.2",
    status="skeleton",
)

__all__ = ["info", "router"]
