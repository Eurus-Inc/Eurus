"""The api role of the AI plane: a FastAPI app on one Uvicorn worker (MBD §6.0.2). Started by `python -m eurus_ai`.

create_app() builds the app around one Chassis (chassis/runtime.py). Tests build their own with test settings. Every
route must be public or name a permission; start-up refuses to run otherwise (fail closed).
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from eurus_ai.chassis.auth import unguarded_routes
from eurus_ai.chassis.errors import install_error_handlers
from eurus_ai.chassis.health import ReadinessProbe
from eurus_ai.chassis.health import router as health_router
from eurus_ai.chassis.middleware import RequestMiddleware
from eurus_ai.chassis.probe import router as probe_router
from eurus_ai.chassis.runtime import Chassis, build_chassis
from eurus_ai.chassis.settings import Settings, get_settings
from eurus_ai.modules import MODULES, bind_modules, configure_modules, registered_consumers, stop_modules


def create_app(settings: Settings | None = None, chassis: Chassis | None = None) -> FastAPI:
    settings = settings or get_settings()
    chassis = chassis or build_chassis(settings)
    configure_modules(settings)
    bind_modules(chassis)
    chassis.consumer_names = [c.name for c in registered_consumers()]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await chassis.start()
        try:
            yield
        finally:
            # Uvicorn has stopped taking requests and waited for in-flight ones (up to the grace period). The modules
            # end what they hold in memory (live turns) while the database is still open; the chassis closes last.
            await stop_modules()
            await chassis.stop()

    # No /docs or /openapi.json: the contract is contracts/openapi/ai.yaml, and an open schema maps the system for an
    # attacker. Every route is therefore one of ours, and each is checked below.
    app = FastAPI(
        title="eurus-ai",
        version=settings.version,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.chassis = chassis
    app.state.probe = ReadinessProbe()
    install_error_handlers(app)
    app.add_middleware(RequestMiddleware)
    app.include_router(health_router)
    app.include_router(probe_router)
    for module in MODULES:
        app.include_router(module.router)

    missing = unguarded_routes(app)
    if missing:
        raise RuntimeError(f"routes with neither public() nor require(<action>): {', '.join(missing)}")
    return app
