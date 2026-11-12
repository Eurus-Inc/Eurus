"""DDE Domain Packs, ontologies, data contracts, structured tables, graph extraction and retrieval.

Public entry point of the knowledge module. Other modules import only from here.
Specification: MBD §6.12, §7, §8.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="knowledge",
    mbd_service="eurus-knowledge-service",
    prefixes=["/api/v1/domains", "/api/v1/graph"],
    spec="MBD §6.12, §7, §8",
    status="skeleton",
)

__all__ = ["info", "router"]
