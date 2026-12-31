"""What the orchestrator needs from its process, set once at start-up (configure_module, then bind).

The entry points (HTTP routes, channel adapters, in-process callers) all reach the same registry and runner through
here, so there is exactly one set of live turns per process. Tests swap the runner or the settings on this object.
"""

from dataclasses import dataclass, field
from typing import Any

from .registry import TurnRegistry
from .runner import PlaceholderRunner, TurnRunner
from .settings import OrchestratorSettings, load_orchestrator_settings


@dataclass
class Runtime:
    settings: OrchestratorSettings
    registry: TurnRegistry
    runner: TurnRunner = field(default_factory=PlaceholderRunner)
    chassis: Any = None  # the process's Chassis (database, lifecycle), set by bind()


_runtime: Runtime | None = None


def configure(settings: OrchestratorSettings | None = None, runner: TurnRunner | None = None) -> Runtime:
    """New settings and a fresh registry. A chassis already bound stays bound (configure runs again in tests)."""
    global _runtime
    s = settings or load_orchestrator_settings()
    bound = _runtime.chassis if _runtime is not None else None
    _runtime = Runtime(s, TurnRegistry(s), runner or PlaceholderRunner(), chassis=bound)
    from .front_door import attach  # the registry starts queued turns through the front door

    attach(_runtime)
    return _runtime


def bind(chassis: Any) -> None:
    current().chassis = chassis


def current() -> Runtime:
    if _runtime is None:
        return configure()
    return _runtime
