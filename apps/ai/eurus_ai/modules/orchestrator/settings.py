"""The orchestrator's entry-layer settings, read once at start-up and checked strictly (decision 0020).

Live turns (one process)
EURUS_ORCHESTRATOR_MAX_CONCURRENT_TURNS_PER_POD  turns running or queued in this process at once (64); more get 503
EURUS_ORCHESTRATOR_MAX_TURNS_PER_TENANT          turns one organization has running or queued here at once (32), so
                                                 one busy organization cannot take every slot from the others
EURUS_ORCHESTRATOR_MAX_TURNS_PER_USER            turns one person has running at once, across conversations (3)
EURUS_ORCHESTRATOR_MAX_QUEUED_PER_SESSION        messages waiting behind a running turn, for surfaces that queue (5)
EURUS_ORCHESTRATOR_TURN_HARD_TIMEOUT_SEC         a turn that has not ended by then is stopped and fails (180)
EURUS_ORCHESTRATOR_SHUTDOWN_WAIT_SEC             at shutdown, how long the stopped turns get to end their logs (10)
The stream (Server-Sent Events)
EURUS_ORCHESTRATOR_SSE_HEARTBEAT_SEC             a `: ping` comment after this long with nothing new (15)
EURUS_ORCHESTRATOR_SSE_RESUME_TTL_SEC            a finished turn's events stay readable this long, for reconnects (600)
EURUS_ORCHESTRATOR_RETAINED_TURNS                ... for at most this many finished turns, oldest dropped first (256)
EURUS_ORCHESTRATOR_RETAINED_TURNS_PER_TENANT     ... and at most this many of one organization's (64), so one busy
                                                 organization cannot push the others' finished turns out
Replies on messaging channels (the delivery ledger)
EURUS_ORCHESTRATOR_DELIVERY_MAX_ATTEMPTS         sends of one reply part before it is given up (3)
EURUS_ORCHESTRATOR_DELIVERY_RETRY_BASE_SEC       wait before the second attempt; each later wait is 4 times longer (30)
EURUS_ORCHESTRATOR_DELIVERY_MAX_WAIT_SEC         the longest wait before a retry (300); a platform asking longer gets
                                                 the part given up, rather than a reply held for hours
EURUS_ORCHESTRATOR_DELIVERY_SEND_TIMEOUT_SEC     a send with no answer by then is an uncertain failure (30)
EURUS_ORCHESTRATOR_DELIVERY_STALE_AFTER_SEC      a part still not delivered after this long is abandoned (86,400)
EURUS_ORCHESTRATOR_DELIVERY_RETENTION_DAYS       delivered and abandoned rows are deleted after this many days (7)
EURUS_ORCHESTRATOR_DELIVERY_SWEEP_INTERVAL_S     how often the retention sweep runs (3,600)
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass

from eurus_ai.chassis.settings import SettingsError


@dataclass(frozen=True, slots=True)
class OrchestratorSettings:
    max_concurrent_turns: int = 64
    max_turns_per_tenant: int = 32
    max_turns_per_user: int = 3
    max_queued_per_session: int = 5
    turn_hard_timeout_s: float = 180.0
    shutdown_wait_s: float = 10.0
    sse_heartbeat_s: float = 15.0
    sse_resume_ttl_s: float = 600.0
    retained_turns: int = 256
    retained_turns_per_tenant: int = 64
    delivery_max_attempts: int = 3
    delivery_retry_base_s: float = 30.0
    delivery_max_wait_s: float = 300.0
    delivery_send_timeout_s: float = 30.0
    delivery_stale_after_s: int = 86_400
    delivery_retention_days: int = 7
    delivery_sweep_interval_s: int = 3_600


def load_orchestrator_settings(env: Mapping[str, str] | None = None) -> OrchestratorSettings:
    env = os.environ if env is None else env
    problems: list[str] = []
    d = OrchestratorSettings()

    def integer(name: str, fallback: int, low: int, high: int) -> int:
        raw = env.get(name)
        if raw is None or raw == "":
            return fallback
        if not raw.isdigit() or not low <= int(raw) <= high:
            problems.append(f'{name} must be a whole number from {low} to {high} (got "{raw}")')
            return fallback
        return int(raw)

    p = "EURUS_ORCHESTRATOR_"
    s = OrchestratorSettings(
        max_concurrent_turns=integer(p + "MAX_CONCURRENT_TURNS_PER_POD", d.max_concurrent_turns, 1, 1_000),
        max_turns_per_tenant=integer(p + "MAX_TURNS_PER_TENANT", d.max_turns_per_tenant, 1, 1_000),
        max_turns_per_user=integer(p + "MAX_TURNS_PER_USER", d.max_turns_per_user, 1, 20),
        max_queued_per_session=integer(p + "MAX_QUEUED_PER_SESSION", d.max_queued_per_session, 0, 50),
        turn_hard_timeout_s=float(integer(p + "TURN_HARD_TIMEOUT_SEC", int(d.turn_hard_timeout_s), 60, 600)),
        shutdown_wait_s=float(integer(p + "SHUTDOWN_WAIT_SEC", int(d.shutdown_wait_s), 1, 120)),
        sse_heartbeat_s=float(integer(p + "SSE_HEARTBEAT_SEC", int(d.sse_heartbeat_s), 5, 60)),
        sse_resume_ttl_s=float(integer(p + "SSE_RESUME_TTL_SEC", int(d.sse_resume_ttl_s), 60, 3_600)),
        retained_turns=integer(p + "RETAINED_TURNS", d.retained_turns, 16, 4_096),
        retained_turns_per_tenant=integer(p + "RETAINED_TURNS_PER_TENANT", d.retained_turns_per_tenant, 4, 4_096),
        delivery_max_attempts=integer(p + "DELIVERY_MAX_ATTEMPTS", d.delivery_max_attempts, 1, 10),
        delivery_retry_base_s=float(integer(p + "DELIVERY_RETRY_BASE_SEC", int(d.delivery_retry_base_s), 1, 600)),
        delivery_max_wait_s=float(integer(p + "DELIVERY_MAX_WAIT_SEC", int(d.delivery_max_wait_s), 10, 3_600)),
        delivery_send_timeout_s=float(integer(p + "DELIVERY_SEND_TIMEOUT_SEC", int(d.delivery_send_timeout_s), 1, 300)),
        delivery_stale_after_s=integer(p + "DELIVERY_STALE_AFTER_SEC", d.delivery_stale_after_s, 600, 604_800),
        delivery_retention_days=integer(p + "DELIVERY_RETENTION_DAYS", d.delivery_retention_days, 1, 90),
        delivery_sweep_interval_s=integer(p + "DELIVERY_SWEEP_INTERVAL_S", d.delivery_sweep_interval_s, 60, 86_400),
    )
    # A share must be smaller than the whole, or the share protects nobody.
    if s.max_turns_per_tenant > s.max_concurrent_turns:
        problems.append("EURUS_ORCHESTRATOR_MAX_TURNS_PER_TENANT must not exceed MAX_CONCURRENT_TURNS_PER_POD")
    if s.retained_turns_per_tenant > s.retained_turns:
        problems.append("EURUS_ORCHESTRATOR_RETAINED_TURNS_PER_TENANT must not exceed RETAINED_TURNS")
    if problems:
        raise SettingsError("Invalid orchestrator configuration:\n  - " + "\n  - ".join(problems))
    return s
