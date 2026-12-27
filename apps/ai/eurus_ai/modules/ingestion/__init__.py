"""Ingestion: uploaded documents into searchable chunks (step 7). Text, Markdown and PDF (text layer).

Public entry point of the ingestion module. Other modules import only from here; retrieval (step 8) reads only the
views `v_retrieval_chunks_v1`, `v_retrieval_vectors_v1` and `v_retrieval_datasets_v1` (migrations.py).

What it does, on two events from the control plane:
  - eurus.dataset.document.uploaded.v1  (lease path) fetch, parse, chunk, embed, store, then answer
                                         eurus.ingestion.document.indexed.v1 or .failed.v1 (pipeline.py);
  - eurus.dataset.document.deleted.v1   (short path) tombstone and remove everything stored for it (state.py).
Plus read-only routes for admins (api.py) and an hourly sweep of leftovers.

Specification: specs/ingestion.md; design: decision 0017.
"""

from eurus_ai.chassis.jobs import PeriodicJob
from eurus_ai.chassis.migrate import register_tenant_migrations
from eurus_ai.chassis.module_info import ModuleInfo
from eurus_ai.chassis.outbox import Consumer

from . import runtime
from .api import router
from .migrations import MIGRATIONS
from .pipeline import apply, compute, on_deleted
from .sweep import sweep

info = ModuleInfo(
    name="ingestion",
    mbd_service="eurus-ingestion-service",
    prefixes=["/api/v1/ingestion"],
    spec="MBD §6.11, §9",
    status="in_progress",
)

register_tenant_migrations("ingestion", MIGRATIONS)

UPLOADED = "eurus.dataset.document.uploaded.v1"
DELETED = "eurus.dataset.document.deleted.v1"


def _consumers() -> list[Consumer]:
    s = runtime.current().settings
    return [
        Consumer.lease(
            "ingestion.uploaded",
            [UPLOADED],
            compute,
            apply,
            lease_seconds=s.lease_s,
            max_run_seconds=s.run_limit_s,
            # One slot per parse child this worker may run, so documents are indexed side by side.
            concurrency=s.parse_concurrency,
        ),
        Consumer.short("ingestion.deleted", [DELETED], on_deleted),
    ]


def _jobs() -> list[PeriodicJob]:
    every = runtime.current().settings.sweep_interval_s
    return [PeriodicJob("ingestion.sweep", every_s=every, lock_key=7340101, run=sweep)]


consumers: list[Consumer] = _consumers()
periodic_jobs: list[PeriodicJob] = _jobs()


def configure_module(platform_settings=None) -> None:
    """Start-up hook: reads and checks the ingestion settings (SettingsError stops the process), then rebuilds the
    consumers and the sweep with them."""
    global consumers, periodic_jobs
    runtime.configure()
    consumers = _consumers()
    periodic_jobs = _jobs()


def bind(chassis) -> None:
    """Start-up hook: the process's database, object store and outbox, for the consumers and the sweep."""
    runtime.bind(chassis)


__all__ = ["info", "router", "consumers", "periodic_jobs", "configure_module", "bind"]
