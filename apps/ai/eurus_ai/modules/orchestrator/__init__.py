"""Conversational turn pipeline with streaming. Specification: MBD §6.14, §17.5 (specs/orchestrator.md)."""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="orchestrator",
    mbd_service="eurus-orchestrator-service",
    prefixes=["/api/v1/chat"],
    spec="MBD §6.14, §17.5",
    status="in_progress",
)

__all__ = ["info", "router"]
