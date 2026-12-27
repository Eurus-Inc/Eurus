"""The worker role of the AI plane: runs every registered outbox consumer (decision 0015, D-5h).

One async task per consumer "slot": a consumer with concurrency 3 has three slots, each claiming and handling one
delivery at a time. Each consumer has its own poll cadence, concurrency and run limit, so a slow ingestion run never
delays a quick bookkeeping consumer (the lesson of the reference platforms' separate queues, without a broker).

Shutdown (SIGTERM): stop claiming at once; running handlers get the grace period (25 s) to finish; then they are
cancelled. A cancelled lease-path handler writes nothing; its lease runs out and another worker continues (R4).
"""

import asyncio
import logging
import time

from eurus_ai.chassis.ids import uuid7
from eurus_ai.chassis.jobs import PeriodicJob
from eurus_ai.chassis.logging import start_request_context
from eurus_ai.chassis.outbox import Consumer
from eurus_ai.chassis.runtime import Chassis

log = logging.getLogger("eurus_ai.worker")

PLATFORM_WAIT_LOG_S = 60


class Worker:
    def __init__(self, chassis: Chassis, consumers: list[Consumer], jobs: list[PeriodicJob] | None = None) -> None:
        self._chassis = chassis
        self._consumers = consumers
        self._jobs = jobs or []
        self._stopping = asyncio.Event()
        self._last_enrol: dict[str, float] = {}

    def stop(self) -> None:
        """Stop claiming new work. Called from the SIGTERM handler."""
        self._chassis.lifecycle.start_draining()
        self._stopping.set()

    async def run(self) -> None:
        chassis = self._chassis
        await chassis.start()
        chassis.consumer_names = [c.name for c in self._consumers]
        try:
            # Consumers start only once the control plane's platform tables exist and tenants are migrated.
            while not self._stopping.is_set() and not await chassis.wait_until_platform_ready(PLATFORM_WAIT_LOG_S):
                log.warning("worker is waiting for the platform tables before starting its consumers")
            if self._stopping.is_set():
                return
            log.info("worker started with %s consumer(s)", len(self._consumers))
            slots = [asyncio.ensure_future(self._slot(c)) for c in self._consumers for _ in range(c.concurrency)]
            if not chassis.settings.background_disabled:
                slots += [asyncio.ensure_future(self._periodic(j)) for j in self._jobs]
            await self._stopping.wait()
            if slots:
                grace = chassis.settings.shutdown_grace_ms / 1000
                _, pending = await asyncio.wait(slots, timeout=grace)
                for t in pending:
                    t.cancel()
                await asyncio.gather(*slots, return_exceptions=True)
                if pending:
                    log.warning(
                        "%s handler(s) were still running after %.0f s and were cancelled",
                        len(pending),
                        grace,
                    )
        finally:
            await chassis.stop()
            log.info("worker stopped")

    async def _slot(self, c: Consumer) -> None:
        outbox = self._chassis.outbox
        while not self._stopping.is_set():
            # Each run gets its own log context, so a line never carries the previous event's tenant.
            start_request_context(uuid7())
            try:
                await outbox.register(c)
                # Enrolling is cheap but not free; once per poll interval per consumer is enough for every slot.
                if time.monotonic() - self._last_enrol.get(c.name, 0.0) >= c.poll_ms / 1000:
                    self._last_enrol[c.name] = time.monotonic()
                    await outbox.enrol(c)
                outcome = await outbox.run_once(c)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():  # type: ignore[union-attr]
                    raise  # shutdown
                # A handler hit someone else's cancellation. The slot must keep working; nothing supervises it.
                log.error("consumer %s: a run was cancelled from outside; continuing", c.name)
                outcome = "none"
            except Exception as err:  # noqa: BLE001 - the database is down or a claim failed: wait, then retry
                log.error(
                    "consumer %s pass failed: %s",
                    c.name,
                    type(err).__name__,
                    extra={"fields": {"consumer": c.name}},
                )
                outcome = "none"
            if outcome == "none":
                try:
                    await asyncio.wait_for(self._stopping.wait(), c.poll_ms / 1000)
                except TimeoutError:
                    pass

    async def _periodic(self, job: PeriodicJob) -> None:
        """Runs one periodic job every `every_s` seconds, under its lock, until the worker stops."""
        while not self._stopping.is_set():
            try:
                await asyncio.wait_for(self._stopping.wait(), job.every_s)
                return  # stopping
            except TimeoutError:
                pass
            start_request_context(uuid7())
            try:
                async with self._chassis.db.with_session_lock(job.lock_key) as locked:
                    if locked:
                        result = await job.run(self._chassis)
                        log.info("job %s done: %s", job.name, result, extra={"fields": {"job": job.name}})
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - a sweep is a safety net: log it and try again next round
                log.error("job %s failed: %s", job.name, type(err).__name__, extra={"fields": {"job": job.name}})
