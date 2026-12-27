"""`python -m eurus_ai`: one image, three roles, chosen by EURUS_AI_ROLE (api, worker, migrate).

The container's start command runs this directly, with no shell in between (decision 0015, D-5k; MBD §6.0.2):
a shell in the image is one more program an attacker could use, and it would not pass SIGTERM on reliably.
"""

import asyncio
import signal
import sys

from eurus_ai.chassis.logging import LogSource, configure_logging
from eurus_ai.chassis.settings import SettingsError, get_settings


def main() -> int:
    try:
        settings = get_settings()
        # Modules with settings of their own (the model gateway) are checked here too, before anything starts.
        from eurus_ai.modules import configure_modules

        configure_modules(settings)
    except SettingsError as err:
        # Before logging exists: one plain message listing every problem, then stop.
        print(err, file=sys.stderr)
        return 2
    configure_logging(
        settings.log_level,
        LogSource(service="eurus-ai", version=settings.version, env=settings.environment, region=settings.region),
    )
    if settings.role == "api":
        return _run_api(settings)
    if settings.role == "worker":
        return _run_worker(settings)
    from eurus_ai.migrate import run_migrate

    return asyncio.run(run_migrate(settings))


def _run_api(settings) -> int:
    import uvicorn

    from eurus_ai.main import create_app

    app = create_app(settings)

    class Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            # Say "not ready" the moment the signal arrives, before Uvicorn starts closing (lifecycle.py, step 1).
            app.state.chassis.lifecycle.start_draining()
            super().handle_exit(sig, frame)

    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=settings.port,
        # One worker per container (MBD §6.0.2): scale with replicas, not processes inside one.
        workers=1,
        # In-flight requests get this long after SIGTERM (D-1h); the platform's hard kill comes at 30 s.
        timeout_graceful_shutdown=settings.shutdown_grace_ms // 1000,
        access_log=False,
        log_config=None,
        server_header=False,
    )
    Server(config).run()
    return 0


def _run_worker(settings) -> int:
    from eurus_ai.chassis.runtime import build_chassis
    from eurus_ai.modules import bind_modules, registered_consumers, registered_jobs
    from eurus_ai.worker import Worker

    async def run() -> None:
        chassis = build_chassis(settings)
        bind_modules(chassis)
        worker = Worker(chassis, registered_consumers(), registered_jobs())
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, worker.stop)
        await worker.run()

    asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main())
