"""Registry of the AI-plane modules (the MBD's AI-plane services)."""

import logging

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


def bind_modules(chassis) -> None:
    """Gives each module that needs them the process's shared pieces (the database, the object store), once the Chassis
    exists. Outbox consumers and periodic jobs are plain functions declared at import time; they reach the chassis
    through the module that bound it (step 7: ingestion)."""
    for m in MODULES:
        hook = getattr(m, "bind", None)
        if hook is not None:
            hook(chassis)


async def stop_modules() -> None:
    """Gives each module that holds work in memory (the orchestrator's live turns) the chance to end it, before the
    chassis closes the database. A module that fails to stop is logged, and the others still stop."""
    for m in MODULES:
        hook = getattr(m, "stop", None)
        if hook is None:
            continue
        try:
            await hook()
        except Exception as err:  # noqa: BLE001 - see the docstring
            logging.getLogger("eurus_ai.modules").error(
                "module %s did not stop cleanly: %s", m.info.name, type(err).__name__
            )


def module_details() -> dict:
    """Each module's own readiness facts, for the platform-only readiness details."""
    return {m.info.name: m.details() for m in MODULES if hasattr(m, "details")}


def registered_consumers() -> list:
    """Every outbox consumer the modules declare (a module lists its own in `consumers`; step 7: ingestion)."""
    return [c for m in MODULES for c in getattr(m, "consumers", ())]


def registered_jobs() -> list:
    """Every periodic job the modules declare (a module lists its own in `periodic_jobs`; step 7: ingestion)."""
    return [j for m in MODULES for j in getattr(m, "periodic_jobs", ())]


__all__ = ["MODULES", "bind_modules", "configure_modules", "module_details", "registered_consumers", "registered_jobs"]
