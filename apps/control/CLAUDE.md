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
