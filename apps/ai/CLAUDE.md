# apps/ai: AI plane (Python 3.12, FastAPI, async)

Nine modules in `eurus_ai/modules/<name>`; `__init__.py` is the only public entry point. Chassis in `eurus_ai/chassis`
(decision 0015). One image, three roles, chosen by `EURUS_AI_ROLE` and started with `python -m eurus_ai` (no shell):
`api` (FastAPI, `eurus_ai/main.py`), `worker` (outbox consumers, `eurus_ai/worker.py`), `migrate` (AI tables of every
tenant, then exit, `eurus_ai/migrate.py`).

- Commands (run in `apps/ai`): `uv run pytest -q` (needs PostgreSQL: `make deps-up`), `uv run ruff check .`,
  `uv run ruff format .`. Run locally with `EURUS_DEV_DEFAULTS=1 uv run python -m eurus_ai`.
- Everything is `async`. Never call blocking code on the event loop: blocking calls go through
  `chassis.blocking.run_io` (bounded thread pool, with a timeout), CPU-heavy work through `run_cpu` (worker role only).
- Database: reach tenant tables only through `db.tenant_tx(ctx)`; platform tables through `db.platform_tx()` or
  `db.platform_query()`. Session advisory locks and `LISTEN` only through `db.with_session_lock` and `db.listen` (the
  session pool). Never create or alter `platform.*` tables: the control chassis owns them.
- Tenant tables: a module registers them with `register_tenant_migrations(...)`; they must pass the migration lint.
- Events: publish with `outbox.publish(tx, ...)` inside the transaction that makes the change; the subject must start
  with `<orgKey>/`. Declare a consumer with `Consumer.short(...)` (database-only work, under a second) or
  `Consumer.lease(...)` (waits on a model, a parser or the network) and list it in the module's `consumers`. Handlers
  must be safe to run again; raise `PermanentError` for input that can never succeed. The protocol is
  `contracts/events/README.md`.
- Routes: every route depends on `require("<action>")` (add the action to `chassis/permissions.py`) or `public()`.
  Start-up refuses a route with neither.
- Outbound HTTP: use the shared `chassis.http` client (timeouts, safe retries, deadlines); never a client per request.
- Only the `gateway` module imports provider SDKs. Other modules call `gateway.chat_stream`, `chat` or `embed` with a
  model class and a `CallContext` (never a model id); a stream always ends with one `MessageEnd` or `StreamError`.
  Tests run on the offline `local` provider (`EURUS_MODEL_GATEWAY_TEST_ADAPTERS=1`, set by `tests/conftest.py`).
- Stream with Server-Sent Events; do not buffer a whole answer before sending the first token.
- Errors: raise `Problem` (or the helpers in `chassis/errors.py`); every answer is problem+json with an `EUR-` code.
- Logs: `logging.getLogger("eurus_ai.<area>")`; extra fields only through `extra={"fields": {...}}` from the allow-list.
  Never log prompts, document text, tokens or secrets.
- A rule shared with the control plane is added as a case in `contracts/conformance/` first; both apps run the cases.
- Dependencies: added by hand; `uv` refuses releases younger than 7 days (`pyproject.toml`). Keep `uv.lock` in step.
