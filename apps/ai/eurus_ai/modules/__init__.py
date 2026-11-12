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

__all__ = ["MODULES"]
