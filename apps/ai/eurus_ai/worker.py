"""Worker role of the AI plane. Run: python -m eurus_ai.worker

Polls the outbox for the events each module consumes (a module lists them in `CONSUMERS`) and runs them.
"""

import asyncio
import logging
import signal

from eurus_ai.chassis.db import Database, set_db
from eurus_ai.chassis.outbox import poll_once
from eurus_ai.chassis.settings import get_platform_settings, get_settings
from eurus_ai.modules import MODULES

log = logging.getLogger("eurus_ai.worker")


async def run(stop: asyncio.Event) -> None:
    db = Database(get_platform_settings().postgres_url)
    await db.open()
    set_db(db)
    consumers = [c for m in MODULES for c in getattr(m, "CONSUMERS", [])]
    interval = get_settings().outbox_poll_ms / 1000
    log.info("eurus-ai worker started; consumers: %s", ", ".join(c[0] for c in consumers) or "none")
    try:
        while not stop.is_set():
            applied = 0
            for name, types, handler, on_dead in consumers:
                applied += await poll_once(db, name, types, handler, on_dead=on_dead)
            if applied == 0:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=interval)
                except TimeoutError:
                    pass
    finally:
        await db.close()
        set_db(None)
        log.info("eurus-ai worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    loop = asyncio.new_event_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        loop.run_until_complete(run(stop))
    finally:
        loop.close()


if __name__ == "__main__":
    main()
