"""The orchestrator: one turn engine with several entry points (MBD §6.14, §17.5; decision 0020).

Public entry point of the orchestrator module. Other modules import only from here.

Entry points built now:
  - HTTP (api.py): the chat route, streamed (SSE) for the web app and API callers, or returned whole for API callers
    that accept JSON; reconnect; Stop. The surface is the token's channel claim.
  - Messaging (channels/): ChannelHub.receive for a message from a registered channel account; the reply goes out
    through the delivery ledger. LoopbackAdapter stands in for a real channel until step 30.
  - In process: run_turn for callers that want the result (evaluation, step 16; later workflows):

        from eurus_ai.modules import orchestrator
        result = await orchestrator.run_turn(caller, orchestrator.TurnRequest(surface=orchestrator.Surface.EVAL, ...))

Every entry point goes through the same front door (front_door.py): limits, the busy rule, the policy, then the runner.
The runner is a placeholder until step 9's answer pipeline replaces it (runner.py).
"""

from eurus_ai.chassis.jobs import PeriodicJob
from eurus_ai.chassis.migrate import register_tenant_migrations
from eurus_ai.chassis.module_info import ModuleInfo

from . import runtime
from .api import router
from .channels import (
    ChannelAdapter,
    ChannelBinding,
    ChannelHub,
    InboundMessage,
    LoopbackAdapter,
    SendResult,
    split_message,
)
from .channels.ledger import sweep as _sweep_deliveries
from .front_door import cancel_turn, run_turn, start_turn
from .front_door import shutdown as _shutdown
from .live import LiveTurn
from .migrations import MIGRATIONS
from .policy import TurnPolicy, resolve_policy
from .runner import PlaceholderRunner, TurnRunner
from .surfaces import SPECS, Surface, SurfaceSpec
from .turns import Caller, TurnEvent, TurnRequest, TurnResult

info = ModuleInfo(
    name="orchestrator",
    mbd_service="eurus-orchestrator-service",
    prefixes=["/api/v1/chat"],
    spec="MBD §6.14, §17.5",
    status="in_progress",
)

register_tenant_migrations("orchestrator", MIGRATIONS)


async def _sweep(chassis) -> dict[str, int]:
    s = runtime.current().settings
    return await _sweep_deliveries(chassis, s.delivery_retention_days, s.delivery_stale_after_s)


def _jobs() -> list[PeriodicJob]:
    every = runtime.current().settings.delivery_sweep_interval_s
    return [PeriodicJob("orchestrator.delivery_retention", every_s=every, lock_key=7340301, run=_sweep)]


periodic_jobs: list[PeriodicJob] = _jobs()


def configure_module(platform_settings=None) -> None:
    """Start-up hook: reads and checks the orchestrator settings (SettingsError stops the process), with a fresh
    registry, then rebuilds the sweep with them."""
    global periodic_jobs
    runtime.configure()
    periodic_jobs = _jobs()


def bind(chassis) -> None:
    """Start-up hook: the process's database and lifecycle (shutting down refuses new turns)."""
    runtime.bind(chassis)


async def stop() -> None:
    """Shutdown hook, before the database closes: queued turns end, running turns are stopped and get
    EURUS_ORCHESTRATOR_SHUTDOWN_WAIT_SEC to end their logs."""
    await _shutdown(runtime.current().settings.shutdown_wait_s)


__all__ = [
    "SPECS",
    "Caller",
    "ChannelAdapter",
    "ChannelBinding",
    "ChannelHub",
    "InboundMessage",
    "LiveTurn",
    "LoopbackAdapter",
    "PlaceholderRunner",
    "SendResult",
    "Surface",
    "SurfaceSpec",
    "TurnEvent",
    "TurnPolicy",
    "TurnRequest",
    "TurnResult",
    "TurnRunner",
    "bind",
    "cancel_turn",
    "configure_module",
    "info",
    "periodic_jobs",
    "resolve_policy",
    "router",
    "run_turn",
    "split_message",
    "start_turn",
]
