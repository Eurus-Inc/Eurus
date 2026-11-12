"""Conversational turn pipeline, SSE streaming, intent, clarification, answer generation.

Public entry point of the orchestrator module. Other modules import only from here.
Specification: MBD §6.14, §17.5.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="orchestrator",
    mbd_service="eurus-orchestrator-service",
    prefixes=["/api/v1/chat"],
    spec="MBD §6.14, §17.5",
    status="skeleton",
)

__all__ = ["info", "router"]
