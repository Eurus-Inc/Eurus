"""Worker role of the AI plane. Run: python -m eurus_ai.worker

The worker will poll the PostgreSQL outbox and run long jobs (ingestion, graph
build, workflow runs, evaluations). No consumers are registered yet, so it only
waits for a stop signal.
"""

import asyncio
import logging
import signal

log = logging.getLogger("eurus_ai.worker")


async def run(stop: asyncio.Event) -> None:
    log.info("eurus-ai worker started; no consumers registered yet")
    await stop.wait()
    log.info("eurus-ai worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    stop = asyncio.Event()
    loop = asyncio.new_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        loop.run_until_complete(run(stop))
    finally:
        loop.close()


if __name__ == "__main__":
    main()
