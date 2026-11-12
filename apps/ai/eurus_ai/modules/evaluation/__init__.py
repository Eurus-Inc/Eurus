"""Evaluation sets and runs, LLM-as-judge, publish gates.

Public entry point of the evaluation module. Other modules import only from here.
Specification: MBD §6.19, §14.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="evaluation",
    mbd_service="eurus-evaluation-service",
    prefixes=["/api/v1/evaluations"],
    spec="MBD §6.19, §14",
    status="skeleton",
)

__all__ = ["info", "router"]
