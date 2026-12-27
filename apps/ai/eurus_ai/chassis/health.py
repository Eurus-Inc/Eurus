"""Endpoints for the platform that runs the app (Docker, Kubernetes, a load balancer). No tenant data.

  GET /healthz/live           "the process is running"        public; checks nothing a restart would not fix
  GET /healthz/ready          "send me traffic"               public; answers only {status}
  GET /healthz/ready/details  pools, failed tenants, backlog  PlatformAdmin only (decision D-1i)

Readiness checks only THIS app's own database, never other services (the control plane, model providers): one service
being down must not make every service look down (MBD §6.0.2).
"""

import asyncio
import time

from fastapi import APIRouter, Depends, Request

from eurus_ai.chassis.auth import public, require
from eurus_ai.chassis.errors import Problem

router = APIRouter(prefix="/healthz", include_in_schema=False)

# One database probe is shared by every readiness call for this long (a load balancer may probe many times a second).
PROBE_CACHE_S = 2.0
PROBE_DEADLINE_S = 1.0


class ReadinessProbe:
    """'Is the database answering?', cached for 2 s, with at most one probe in flight however many callers ask."""

    def __init__(self) -> None:
        self._ok_until = 0.0
        self._in_flight: asyncio.Task | None = None

    async def check(self, db) -> bool:
        if time.monotonic() < self._ok_until:
            return True
        if self._in_flight is None:
            self._in_flight = asyncio.ensure_future(self._probe(db))
        return await asyncio.shield(self._in_flight)

    async def _probe(self, db) -> bool:
        try:
            await db.ping(PROBE_DEADLINE_S)
            self._ok_until = time.monotonic() + PROBE_CACHE_S
            return True
        except Exception:  # noqa: BLE001 - any failure means "not ready"
            return False
        finally:
            self._in_flight = None


async def _check(request: Request) -> None:
    chassis = request.app.state.chassis
    if chassis.lifecycle.draining:
        raise Problem(503, "EUR-API-0503", "Shutting down")
    if not chassis.platform_ready:
        # The control plane has not created (or upgraded) the platform tables yet, or migrations are still running.
        raise Problem(503, "EUR-API-0503", "Not ready yet")
    if not await request.app.state.probe.check(chassis.db):
        # The real error may include the host or user name, so the client gets a fixed message.
        raise Problem(503, "EUR-API-0503", "Database is not reachable")


@router.get("/live", dependencies=[Depends(public())])
async def live() -> dict:
    return {"status": "ok"}


@router.get("/ready", dependencies=[Depends(public())])
async def ready(request: Request) -> dict:
    await _check(request)
    return {"status": "ok"}


@router.get("/ready/details", dependencies=[Depends(require("platform.readiness.read"))])
async def details(request: Request) -> dict:
    await _check(request)
    chassis = request.app.state.chassis
    from eurus_ai.modules import MODULES, module_details  # imported here: the modules import the chassis

    return {
        "status": "ok",
        "app": "eurus-ai",
        "role": chassis.settings.role,
        "modules": [m.info.model_dump() for m in MODULES],
        "pools": chassis.db.stats(),
        "tenantsUnavailable": chassis.migrator.failures(),
        "outbox": await chassis.outbox.backlog(chassis.consumer_names),
        "keysAgeSeconds": chassis.keys.age_seconds() if chassis.keys else None,
        "moduleDetails": module_details(),
    }
