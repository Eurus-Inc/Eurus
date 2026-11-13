"""Fetch, parse, chunk, embed; owns the chunk index.

Runs in the worker: `CONSUMERS` lists what it consumes from the outbox. Specification: MBD §6.11, §9
(slice: specs/ingestion.md).
"""

from eurus_ai.chassis.module_info import ModuleInfo

from . import migrations  # noqa: F401  (registers the tenant tables)
from .api import router
from .service import CONSUMERS

info = ModuleInfo(
    name="ingestion",
    mbd_service="eurus-ingestion-service",
    prefixes=["/api/v1/ingestion"],
    spec="MBD §6.11, §9",
    status="in_progress",
)

__all__ = ["CONSUMERS", "info", "router"]
