"""Who may do what: one central table, the same shape as the control plane's (permissions.ts, D-2k, D-2f).

A route names the ACTION it performs (``Depends(require("ai.context.read"))``). This file decides which roles may
perform it and in which SCOPE:
  - "platform" actions need a platform token (``eurus.tid`` = "_platform"); a tenant token can never perform them;
  - "tenant" actions need a tenant token, for the tenant the token names.
Every route must be public or name an action; app start-up refuses a route that does neither (fail closed, auth.py).
"""

from dataclasses import dataclass
from typing import Literal

ROLE_GROUPS: dict[str, tuple[str, ...]] = {
    # Those who manage datasets and their documents (the control plane's datasetWriters).
    "datasetManagers": ("OrgAdmin", "Admin", "DatasetAdmin"),
    # Everyone who belongs to a tenant.
    "members": (
        "OrgAdmin",
        "Admin",
        "DatasetAdmin",
        "User",
        "ExternalUser",
        "Builder",
        "LiveAgent",
        "Auditor",
    ),
    # Everyone who may ask an assistant (every tenant role except Auditor, as the control plane's conversation.use).
    "chatUsers": ("OrgAdmin", "Admin", "DatasetAdmin", "User", "ExternalUser", "Builder", "LiveAgent"),
    # Operators of the whole platform.
    "platformAdmins": ("PlatformAdmin",),
}


@dataclass(frozen=True, slots=True)
class Rule:
    scope: Literal["platform", "tenant"]
    roles: tuple[str, ...]


# Every action a route can name. Adding a route with a new action means adding one line here.
PERMISSIONS: dict[str, Rule] = {
    "platform.readiness.read": Rule("platform", ROLE_GROUPS["platformAdmins"]),
    # The step 5 probe route (D-5j): the caller's own context, nothing more.
    "ai.context.read": Rule("tenant", ROLE_GROUPS["members"]),
    # Ingestion's read-only routes (step 7, D-7s): what happened to a document, for those who manage datasets.
    "ingestion.jobs.read": Rule("tenant", ROLE_GROUPS["datasetManagers"]),
    "ingestion.chunks.read": Rule("tenant", ROLE_GROUPS["datasetManagers"]),
    "ingestion.logs.read": Rule("tenant", ROLE_GROUPS["datasetManagers"]),
    # Direct search over datasets (step 8, D-8c): those who manage datasets and those who build assistants. End users
    # search through an assistant (step 13), never a dataset directly (MBD ADR-105).
    "search.query": Rule("tenant", (*ROLE_GROUPS["datasetManagers"], "Builder")),
    # The orchestrator's chat routes (decision 0020): ask, reconnect to a turn's stream, Stop. Reading and stopping a
    # turn is further limited to the person who started it.
    "chat.turn.create": Rule("tenant", ROLE_GROUPS["chatUsers"]),
    "chat.turn.read": Rule("tenant", ROLE_GROUPS["chatUsers"]),
    "chat.turn.cancel": Rule("tenant", ROLE_GROUPS["chatUsers"]),
}


def can(roles: tuple[str, ...], platform: bool, action: str) -> bool:
    """The one place that answers "may this caller perform this action?". An unknown action is never allowed."""
    rule = PERMISSIONS.get(action)
    if rule is None:
        return False
    if (rule.scope == "platform") != platform:
        return False
    return any(r in roles for r in rule.roles)
