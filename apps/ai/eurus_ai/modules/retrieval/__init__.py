"""Hybrid retrieval, fusion, re-rank, access filtering.

Public entry point of the retrieval module. Other modules import only from here.
Specification: MBD §6.13, §10.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="retrieval",
    mbd_service="eurus-retrieval-service",
    prefixes=["/api/v1/search", "/internal/v1/retrieve"],
    spec="MBD §6.13, §10",
    status="skeleton",
)

__all__ = ["info", "router"]
