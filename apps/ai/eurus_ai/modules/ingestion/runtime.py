"""What the ingestion module needs from its process, set once at start-up (configure_module, then bind).

Outbox consumers are plain functions declared when the module is imported; they reach the database, the object store
and the settings through here. Tests can replace a piece (a fake parse child, a scanner) on the same object.
"""

import asyncio
from dataclasses import dataclass, field
from typing import Any

from .content_check import MalwareScanner, NoScanner
from .settings import IngestionSettings, load_ingestion_settings


@dataclass
class Runtime:
    settings: IngestionSettings
    chassis: Any = None  # the process's Chassis (db, objects, outbox), set by bind()
    scanner: MalwareScanner = field(default_factory=NoScanner)
    # Replaces the parse child's command line (tests: a child that sleeps, crashes or prints garbage).
    child_command: list[str] | None = None
    parse_slots: asyncio.Semaphore | None = None

    def slots(self) -> asyncio.Semaphore:
        if self.parse_slots is None:
            self.parse_slots = asyncio.Semaphore(self.settings.parse_concurrency)
        return self.parse_slots


_runtime: Runtime | None = None


def configure(settings: IngestionSettings | None = None) -> Runtime:
    """New settings. A chassis already bound stays bound (configure runs again in tests)."""
    global _runtime
    bound = _runtime.chassis if _runtime is not None else None
    _runtime = Runtime(settings or load_ingestion_settings(), chassis=bound)
    return _runtime


def bind(chassis: Any) -> None:
    current().chassis = chassis


def current() -> Runtime:
    global _runtime
    if _runtime is None:
        _runtime = Runtime(load_ingestion_settings())
    return _runtime
