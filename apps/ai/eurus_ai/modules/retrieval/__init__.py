"""Retrieval: hybrid search over the chunks ingestion publishes, with a score from 0 to 1 (step 8; decision 0018).

Public entry point of the retrieval module. Other modules import only from here:

    from eurus_ai.modules import retrieval
    result = await retrieval.retrieve(ctx, retrieval.RetrieveRequest(dataset_ids=..., query=retrieval.QueryText(q)))
    around = await retrieval.neighbours(ctx, refs, dataset_ids=...)      # step 9's context assembly

Plus the admin search route `POST /api/v1/search` (api.py) and a daily sweep of the query log (worker role).
Reads only ingestion's views `v_retrieval_chunks_v1`, `v_retrieval_vectors_v1`, `v_retrieval_datasets_v1`; writes only
its own `retrieval_query_logs`.

Specification: specs/retrieval.md; design: decision 0018.
"""

from eurus_ai.chassis.jobs import PeriodicJob
from eurus_ai.chassis.migrate import register_tenant_migrations
from eurus_ai.chassis.module_info import ModuleInfo

from . import querylog, runtime
from .api import router
from .deadline import Deadline
from .migrations import MIGRATIONS
from .service import neighbours, retrieve
from .types import (
    Availability,
    ChunkScores,
    NeighbourChunk,
    NeighbourRef,
    Neighbours,
    NoContextReason,
    QueryText,
    RetrievedChunk,
    RetrieveRequest,
    RetrieveResult,
)

info = ModuleInfo(
    name="retrieval",
    mbd_service="eurus-retrieval-service",
    prefixes=["/api/v1/search", "/internal/v1/retrieve"],
    spec="MBD §6.13, §10",
    status="in_progress",
)

register_tenant_migrations("retrieval", MIGRATIONS)


async def _sweep(chassis) -> dict[str, int]:
    return await querylog.sweep(chassis, runtime.current().settings.query_log_retention_days)


def _jobs() -> list[PeriodicJob]:
    every = runtime.current().settings.query_log_sweep_interval_s
    return [PeriodicJob("retrieval.querylog_retention", every_s=every, lock_key=7340201, run=_sweep)]


periodic_jobs: list[PeriodicJob] = _jobs()


def configure_module(platform_settings=None) -> None:
    """Start-up hook: reads and checks the retrieval settings (SettingsError stops the process), then rebuilds the
    sweep with them."""
    global periodic_jobs
    runtime.configure()
    periodic_jobs = _jobs()


def bind(chassis) -> None:
    """Start-up hook: the process's database, for retrieve() and the sweep."""
    runtime.bind(chassis)


__all__ = [
    "Availability",
    "ChunkScores",
    "Deadline",
    "NeighbourChunk",
    "NeighbourRef",
    "Neighbours",
    "NoContextReason",
    "QueryText",
    "RetrieveRequest",
    "RetrieveResult",
    "RetrievedChunk",
    "bind",
    "configure_module",
    "info",
    "neighbours",
    "periodic_jobs",
    "retrieve",
    "router",
]
