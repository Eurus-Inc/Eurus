"""API role of the AI plane. Run: uvicorn eurus_ai.main:app"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from eurus_ai.chassis.db import Database, get_db, set_db
from eurus_ai.chassis.errors import Problem, install_error_handlers
from eurus_ai.chassis.settings import get_platform_settings, get_settings
from eurus_ai.modules import MODULES


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    db = Database(get_platform_settings().postgres_url)
    await db.open()
    set_db(db)
    app.state.control = httpx.AsyncClient(base_url=get_settings().control_url, timeout=httpx.Timeout(10.0))
    try:
        yield
    finally:
        await app.state.control.aclose()
        await db.close()
        set_db(None)


def create_app() -> FastAPI:
    app = FastAPI(title="eurus-ai", version="0.1.0", lifespan=lifespan)
    install_error_handlers(app)

    @app.get("/healthz/live", include_in_schema=False)
    async def live() -> dict:
        return {"status": "ok"}

    @app.get("/healthz/ready", include_in_schema=False)
    async def ready() -> dict:
        # This app's own database only; never downstream services.
        try:
            async with get_db().pool.connection() as conn:
                await conn.execute("SELECT 1")
        except Exception as exc:
            raise Problem(503, "EUR-API-0503", "Database is not reachable") from exc
        return {"status": "ok", "app": "eurus-ai", "modules": [m.info.model_dump() for m in MODULES]}

    for module in MODULES:
        app.include_router(module.router)

    return app


app = create_app()
