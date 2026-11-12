"""Fetch, parse, OCR, chunk, embed, summarise; owns the chunk index.

Public entry point of the ingestion module. Other modules import only from here.
Specification: MBD §6.11, §9.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="ingestion",
    mbd_service="eurus-ingestion-service",
    prefixes=["/api/v1/ingestion"],
    spec="MBD §6.11, §9",
    status="skeleton",
)

__all__ = ["info", "router"]
