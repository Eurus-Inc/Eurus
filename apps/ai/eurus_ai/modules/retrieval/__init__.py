"""Hybrid retrieval, fusion. Other modules call `retrieve`. Specification: MBD §6.13, §10 (specs/retrieval.md)."""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router
from .service import RetrievedChunk, fuse, retrieve

info = ModuleInfo(
    name="retrieval",
    mbd_service="eurus-retrieval-service",
    prefixes=["/api/v1/search", "/internal/v1/retrieve"],
    spec="MBD §6.13, §10",
    status="in_progress",
)

__all__ = ["RetrievedChunk", "fuse", "info", "retrieve", "router"]
