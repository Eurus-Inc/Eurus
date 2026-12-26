# apps/control: control plane (TypeScript, NestJS 11 on Fastify)

Ten modules in `src/modules/<name>`, each a Nest module with `index.ts` as its only public entry point.
Shared chassis in `src/chassis`: config, database access (`Db.withTenant` sets the tenant schema), migrations, ids (UUIDv7),
problem+json (`Problem`, `ProblemFilter`), request validation, pagination cursors, tenant context, health.
Tests run against a real PostgreSQL (`make deps-up` locally; a service container in CI).

- Commands: `npm run build --workspace apps/control`, `npm test --workspace apps/control` (Node's built-in test runner on compiled output).
- Controllers are thin: validate, call the service, map errors. Business logic lives in the service; SQL lives in a repository.
- Repositories take a `TenantContext`. Never accept an org key string.
- Errors: throw `HttpException`; the global filter renders RFC 9457. Domain error codes are `EUR-<AREA>-nnnn` with nnnn at least 1000.
- Register a new module in `src/modules.ts`.
- Do not import a model-provider SDK here. Anything that needs a model goes through the AI plane's gateway.
- Database: reach tenant tables only through `Db.withTenant`; platform tables through `Db.transaction` or `Db.platformQuery`.
  Only `chassis/db.ts` may import `pg` or touch the pool (the boundary check fails otherwise).
- Query parameters: a route accepts only those it lists with `@QueryParams(...)`; anything else gets 400.
- Settings: `chassis/config.ts` is strict; local runs and tests set `EURUS_DEV_DEFAULTS=1`.
- A module that owns tenant tables adds an isolation probe to `src/isolation.test.ts`, and its migrations must pass
  `chassis/migration-lint.ts` (no UPDATE/DELETE, column type changes, drops or indexes on existing tables).
- Permissions: every protected route names an action with `@Permission('<area>.<verb>')`; add the action to
  `chassis/permissions.ts` (scope and role group). A route with neither `@Public` nor `@Permission` is refused.
- Outbox: publish with `Outbox.publish(tx, event)` inside the transaction that makes the change; the subject must start
  with `<orgKey>/` (the chassis checks it at publish and before every handler). A consumer handler must be safe to run
  again; throw `PermanentError` for input that can never succeed (it parks at once), anything else is retried with
  back-off. The protocol shared with the Python side is `contracts/events/README.md`.
- A rule shared with the AI plane (tokens, request ids, error bodies, the outbox) is a case in `contracts/conformance/`;
  `src/conformance.test.ts` runs every case. Add the case first.
- Background jobs that must run on one replica only use `Db.withSessionLock(key, fn)` and act as `tenantContextForJob(...)`.
  Loop over tenants so one broken tenant is logged and skipped. Tests set `EURUS_CONTROL_BACKGROUND_DISABLED=1` and call
  the job methods directly.
