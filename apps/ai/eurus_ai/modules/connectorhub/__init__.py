"""Connector instances, credential references, sync cursors, MCP tool servers.

Public entry point of the connectorhub module. Other modules import only from here.
Specification: MBD §6.18, §19.
"""

from eurus_ai.chassis.module_info import ModuleInfo

from .api import router

info = ModuleInfo(
    name="connectorhub",
    mbd_service="eurus-connector-hub",
    prefixes=["/api/v1/connectors"],
    spec="MBD §6.18, §19",
    status="skeleton",
)

__all__ = ["info", "router"]
