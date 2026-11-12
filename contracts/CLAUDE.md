# contracts: the wire contract

Written before code. A change here and the code that implements it land in the same pull request.

- OpenAPI 3.1 per app (`openapi/`), JSON Schema 2020-12 for shared types (`schemas/`), one schema per event (`events/`), error codes in `errors.json`.
- Additive changes only within `/api/v1`. A breaking change needs a new `/v2` path and an ADR (`record-decision` skill).
- Event types look like `eurus.<domain>.<entity>.<verb>.v<n>`; events are thin (IDs, state, counts); never put content in an event.
- Validate every JSON file parses before committing.
