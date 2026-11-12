"""Model register, routing by model class, BYOK, budgets, failover, provider adapters, usage ledger.

Public entry point of the gateway module. Other modules import only from here.
Specification: MBD §6.15, §12.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="gateway",
    mbd_service="eurus-model-gateway",
    prefixes=["/internal/v1/llm", "/api/v1/models"],
    spec="MBD §6.15, §12",
    status="skeleton",
)

__all__ = ["info", "router"]
