"""Periodic background jobs of the worker role (step 7: ingestion's hourly leftover sweep).

A module lists its jobs in `periodic_jobs`; the worker runs each one every `every_s` seconds. A job runs under a session
advisory lock (`lock_key`), so with several worker replicas only one runs it at a time; the others skip that round. A
job that fails is logged and tried again at its next round: a sweep is a safety net, never on the path of a request.

Jobs do not run when EURUS_AI_BACKGROUND_DISABLED=1 (tests drive them by hand).
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PeriodicJob:
    name: str
    every_s: float
    # A number unique to this job, in the AI plane's lock space (7340100 and up), so two jobs never share a lock.
    lock_key: int
    # Called with the process's Chassis. Returns anything worth logging (counts), or None.
    run: Callable[[Any], Awaitable[Any]]

    def __post_init__(self) -> None:
        if not self.name or self.every_s < 1:
            raise ValueError(f"periodic job {self.name!r}: a name and an interval of at least 1 s are required")
