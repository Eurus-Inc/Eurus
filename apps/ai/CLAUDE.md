# apps/ai: AI plane (Python 3.12, FastAPI, async)

Nine modules in `eurus_ai/modules/<name>`; `__init__.py` is the only public entry point. Chassis in `eurus_ai/chassis`.
One image, two roles: `api` (`eurus_ai.main:app`) and `worker` (`python -m eurus_ai.worker`).

- Commands (run in `apps/ai`): `uv run pytest -q`, `uv run ruff check .`.
- Everything is `async`. Never call blocking code (file parsing, CPU-heavy loops, sync HTTP) on the event loop; use a worker or `asyncio.to_thread`.
- Only the `gateway` module imports provider SDKs. Other modules ask it for a model class.
- Stream with Server-Sent Events; do not buffer a whole answer before sending the first token.
- Pydantic models at every boundary. Return problem+json errors through `chassis/errors.py`.
- Latency matters here: no per-request client construction (reuse connection pools), no N+1 queries, set timeouts on every outbound call. See `docs/ARCHITECTURE.md`, "Latency".
