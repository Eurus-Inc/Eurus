"""The migrate role: applies every AI module's tenant tables for every tenant, prints a report, exits (D-5f).

The MBD's "migrate job per release" (§6.0.2): the deploy runs it before rolling out the new api and worker, and stops if
it fails. Exit 0 when every tenant is up to date, 1 when at least one failed (the report says which), 2 when the
platform tables are missing (the control plane has not been deployed or migrated yet).
"""

import json
import logging
import sys

from eurus_ai.chassis.db import Database
from eurus_ai.chassis.migrate import Migrator
from eurus_ai.chassis.platform_check import missing_platform_columns
from eurus_ai.chassis.settings import Settings

log = logging.getLogger("eurus_ai.migrate_role")


async def run_migrate(settings: Settings, out=None) -> int:
    out = out or sys.stdout
    db = Database(settings)
    await db.open()
    try:
        await db.request_pool.wait(timeout=settings.db.pool_timeout_ms / 1000)
        missing = await missing_platform_columns(db)
        if missing:
            out.write(json.dumps({"status": "platform_missing", "missing": missing}) + "\n")
            return 2
        migrator = Migrator(db)
        report = await migrator.migrate_all()
        failures = migrator.failures()
        out.write(
            json.dumps({"status": "ok" if not failures else "failed", **report, "tenantsFailed": failures}) + "\n"
        )
        return 0 if not failures else 1
    finally:
        await db.close()
