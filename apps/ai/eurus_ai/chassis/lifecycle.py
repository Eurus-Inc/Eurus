"""Shutting down without dropping work (the twin of the control plane's chassis/lifecycle.ts, decision D-1h).

When the platform (Docker, Kubernetes) wants the process to stop it sends SIGTERM and, some seconds later, SIGKILL.
In that window the order is:
  1. Say "not ready" at once (readiness answers 503), so the load balancer stops sending new requests here.
  2. api: let in-flight requests finish (up to the grace period). worker: stop claiming events and let running handlers
     finish; after the grace period cancel them. Their leases run out and another worker continues.
  3. Close the database pools LAST, because the work in step 2 still needs them.
"""

import time


class Lifecycle:
    def __init__(self) -> None:
        self._draining_since: float | None = None

    @property
    def draining(self) -> bool:
        """True from the moment shutdown starts. Readiness reports 503 while this is true."""
        return self._draining_since is not None

    def start_draining(self) -> None:
        """Marks the process as shutting down. Safe to call more than once."""
        if self._draining_since is None:
            self._draining_since = time.monotonic()
