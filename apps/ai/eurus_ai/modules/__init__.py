"""Registry of the AI-plane modules (the MBD's AI-plane services)."""

from . import (
    agentruntime,
    connectorhub,
    evaluation,
    gateway,
    guardrails,
    ingestion,
    knowledge,
    orchestrator,
    retrieval,
)

MODULES = [
    gateway,
    ingestion,
    retrieval,
    orchestrator,
    guardrails,
    evaluation,
    knowledge,
    agentruntime,
    connectorhub,
]


def registered_consumers() -> list:
    """Every outbox consumer the modules declare (a module lists its own in `consumers`). None exist in step 5."""
    return [c for m in MODULES for c in getattr(m, "consumers", ())]


__all__ = ["MODULES", "registered_consumers"]
