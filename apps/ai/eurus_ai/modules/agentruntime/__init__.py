"""EWF to LangGraph execution, runs, checkpoints, human approvals, classification runtime.

Public entry point of the agentruntime module. Other modules import only from here.
Specification: MBD §6.17, §18.5.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="agentruntime",
    mbd_service="eurus-agent-runtime",
    prefixes=["/api/v1/runs"],
    spec="MBD §6.17, §18.5",
    status="skeleton",
)

__all__ = ["info", "router"]
