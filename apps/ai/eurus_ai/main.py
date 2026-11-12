"""API role of the AI plane. Run: uvicorn eurus_ai.main:app"""

from fastapi import FastAPI

from eurus_ai.chassis.errors import install_error_handlers
from eurus_ai.modules import MODULES


def create_app() -> FastAPI:
    app = FastAPI(title="eurus-ai", version="0.0.0")
    install_error_handlers(app)

    @app.get("/healthz/live", include_in_schema=False)
    async def live() -> dict:
        return {"status": "ok"}

    @app.get("/healthz/ready", include_in_schema=False)
    async def ready() -> dict:
        # Will check this app's own stores once they are wired; never downstream services.
        return {
            "status": "ok",
            "app": "eurus-ai",
            "modules": [m.info.model_dump() for m in MODULES],
        }

    for module in MODULES:
        app.include_router(module.router)

    return app


app = create_app()
