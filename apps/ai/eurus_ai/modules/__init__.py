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


def configure_modules(settings=None) -> None:
    """Gives each module that has settings of its own the chance to build itself, once, at start-up.

    A module raises SettingsError for a bad or forbidden configuration, so the process stops before serving anything
    (fail closed). Step 6: the model gateway (which refuses the offline provider in civic and prod).
    """
    for m in MODULES:
        hook = getattr(m, "configure_module", None)
        if hook is not None:
            hook(settings)


def module_details() -> dict:
    """Each module's own readiness facts, for the platform-only readiness details."""
    return {m.info.name: m.details() for m in MODULES if hasattr(m, "details")}


def registered_consumers() -> list:
    """Every outbox consumer the modules declare (a module lists its own in `consumers`). None exist in step 5."""
    return [c for m in MODULES for c in getattr(m, "consumers", ())]


__all__ = ["MODULES", "configure_modules", "module_details", "registered_consumers"]
