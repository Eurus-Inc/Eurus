"""The chassis of one process: every shared piece, built once, started and stopped in the right order.

Start-up (api and worker), from the step 5 design §7.3:
  1. settings were already read (a missing value stopped the process with one message listing every problem);
  2. open the pools (without waiting: if the database is down, the process stays up but not ready);
  3. warm the key list (api only; a failure is not fatal, tokens get 503 until it loads);
  4. wait for the control plane's platform tables (checked every 5 s, D-5e), then migrate the AI tables of every tenant
     (one failing tenant is skipped and recorded, D-1l);
  5. ready.
Shutdown: draining first, the work finishes, the pools close last (lifecycle.py).
"""

import asyncio
import logging
from dataclasses import dataclass, field

from eurus_ai.chassis.auth import Authenticator, KeySource
from eurus_ai.chassis.blocking import Blocking
from eurus_ai.chassis.db import Database
from eurus_ai.chassis.http import HttpClient
from eurus_ai.chassis.keys import ResilientKeySet, StaticKey
from eurus_ai.chassis.lifecycle import Lifecycle
from eurus_ai.chassis.migrate import Migrator
from eurus_ai.chassis.objectstore import LocalDiskObjectStore, ObjectStore
from eurus_ai.chassis.outbox import Outbox
from eurus_ai.chassis.platform_check import missing_platform_columns
from eurus_ai.chassis.settings import Settings

log = logging.getLogger("eurus_ai.runtime")

PLATFORM_RECHECK_S = 5.0


def build_keys(settings: Settings) -> KeySource | None:
    """The key source: the provider's key list when a URL is set (production), else one fixed public key (local)."""
    if settings.jwks_url:
        return ResilientKeySet(settings.jwks_url)
    if settings.jwt_public_key_pem:
        return StaticKey(settings.jwt_public_key_pem)
    return None


@dataclass
class Chassis:
    settings: Settings
    db: Database
    lifecycle: Lifecycle
    migrator: Migrator
    keys: KeySource | None
    auth: Authenticator
    outbox: Outbox
    http: HttpClient
    blocking: Blocking
    # Uploaded files, read only (ingestion, step 7).
    objects: ObjectStore
    # Names of the consumers this process runs (worker role), for the readiness details.
    consumer_names: list[str] = field(default_factory=list)
    # Platform columns still missing (D-5e). None until the first successful check.
    platform_missing: list[str] | None = None
    # True once the platform tables exist and every tenant's migration has been tried.
    platform_ready: bool = False
    _platform_task: asyncio.Task | None = None

    async def start(self) -> None:
        await self.db.open()
        if isinstance(self.keys, ResilientKeySet):
            # In the background: a provider outage must not delay start-up.
            asyncio.ensure_future(self.keys.warm())
        self._platform_task = asyncio.ensure_future(self._wait_for_platform())

    async def wait_until_platform_ready(self, timeout_s: float) -> bool:
        """For callers that must not start before the platform is ready (the worker's consumers, tests)."""
        if self._platform_task is None:
            return False
        try:
            await asyncio.wait_for(asyncio.shield(self._platform_task), timeout_s)
        except TimeoutError:
            return False
        return self.platform_ready

    async def _wait_for_platform(self) -> None:
        while True:
            try:
                self.platform_missing = await missing_platform_columns(self.db)
                if not self.platform_missing:
                    report = await self.migrator.migrate_all()
                    if report["failed"]:
                        log.error(
                            "%s of %s tenants could not be migrated",
                            report["failed"],
                            report["checked"],
                            extra={"fields": {"tenants_failed": report["failed"]}},
                        )
                    self.platform_ready = True
                    return
                log.warning("waiting for the control plane's platform tables: %s", ", ".join(self.platform_missing))
            except Exception as err:  # noqa: BLE001 - the database may still be starting
                log.warning("platform check failed (%s); retrying", type(err).__name__)
            await asyncio.sleep(PLATFORM_RECHECK_S)

    async def stop(self) -> None:
        """Last step of shutdown: everything that holds connections or threads is closed."""
        self.lifecycle.start_draining()
        if self._platform_task is not None:
            self._platform_task.cancel()
            await asyncio.gather(self._platform_task, return_exceptions=True)
        await self.http.close()
        self.blocking.close()
        await self.db.close()


def build_chassis(settings: Settings, *, keys: KeySource | None = None, worker_id: str | None = None) -> Chassis:
    db = Database(settings)
    migrator = Migrator(db)
    key_source = keys if keys is not None else build_keys(settings)
    # CPU-heavy work goes to processes only in the worker role (R5): a PDF must never freeze the api.
    blocking = Blocking(settings.threads_max, settings.processes_max if settings.role == "worker" else 0)
    return Chassis(
        settings=settings,
        db=db,
        lifecycle=Lifecycle(),
        migrator=migrator,
        keys=key_source,
        auth=Authenticator(settings, db, key_source, migrator),
        # The outbox asks the migrator whether a tenant's AI tables are ready before running its events (D-5f).
        outbox=Outbox(db, worker_id, migrator),
        http=HttpClient(settings.http),
        blocking=blocking,
        objects=LocalDiskObjectStore(settings.object_dir, blocking, settings.object_read_timeout_ms / 1000),
    )
