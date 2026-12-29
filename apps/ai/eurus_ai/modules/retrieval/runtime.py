"""What the retrieval module needs from its process, set once at start-up (configure_module, then bind).

`retrieve()` is a plain function the orchestrator calls in the same process (D-8d), so it reaches the database and the
settings through here rather than through a request. Tests can swap the settings or the scope policy on this object.
"""

from dataclasses import dataclass, field
from typing import Any

from .scope import DatasetManagersPolicy, ScopePolicy
from .settings import RetrievalSettings, load_retrieval_settings


@dataclass
class Runtime:
    settings: RetrievalSettings
    chassis: Any = None  # the process's Chassis (its db), set by bind()
    policy: ScopePolicy = field(default_factory=DatasetManagersPolicy)


_runtime: Runtime | None = None


def configure(settings: RetrievalSettings | None = None) -> Runtime:
    """New settings. A chassis already bound stays bound (configure runs again in tests)."""
    global _runtime
    bound = _runtime.chassis if _runtime is not None else None
    _runtime = Runtime(settings or load_retrieval_settings(), chassis=bound)
    return _runtime


def bind(chassis: Any) -> None:
    current().chassis = chassis


def current() -> Runtime:
    global _runtime
    if _runtime is None:
        _runtime = Runtime(load_retrieval_settings())
    return _runtime
