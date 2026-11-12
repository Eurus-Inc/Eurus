---
name: add-endpoint
description: Add one HTTP endpoint to a Eurus module the contract-first way, following the API conventions. Use for any new or changed route.
---

# Add an endpoint

1. **Contract.** Add the path to the right OpenAPI file in `contracts/openapi/`. Follow the conventions:
   - Paths `/api/v1/<plural-kebab-collection>/{id}/<sub>`; custom actions use a colon, `POST /api/v1/datasets/{id}:retrain`; internal APIs under `/internal/v1/`.
   - Lists use cursor pagination (`limit` default 25, max 100, `cursor`); response `{items[], page{nextCursor, limit}}`.
   - `POST` creates and returns `201` with `Location`; long work returns `202` with an operation resource.
   - Mutable resources return `ETag`; `PUT`/`PATCH`/`DELETE` on configuration require `If-Match`.
   - Errors are `application/problem+json` with `EUR-<AREA>-nnnn`; add new codes to `contracts/errors.json`.
   - Unknown request fields return `400`.
2. **Auth.** Name the roles allowed. The tenant comes only from the token.
3. **Code.** Route, validation, service, repository. Add the route's prefix to the module's info file if it is new.
4. **Tests.** Success, validation failure, forbidden role, and cross-tenant access (must return 404, not 403, so existence is not revealed).
5. **Docs.** Update the "Endpoints" section of `specs/<module>.md`.
