# Eurus: instructions for coding agents

Read [README.md](README.md) first. The build order and weekly scope are in [docs/BUILD-PLAN.md](docs/BUILD-PLAN.md).

## Where things are

- Why decisions were made: `docs/decisions/`. Architecture, rules and latency practices: `docs/ARCHITECTURE.md`. What is done: `docs/PROGRESS.md`.
- Skills in `.claude/skills`: `new-module`, `slice-spec`, `add-endpoint`, `record-decision`, `pre-pr-review`. Subagents in `.claude/agents`: `rules-reviewer`, `spec-slicer`.
- Each app and `contracts/` has its own `CLAUDE.md` with local conventions.
- Hooks in `.claude/settings.json` block pushes to `main`, force pushes and attribution lines, and re-run the boundary check after edits.
- Record a decision with the `record-decision` skill; add a line to `docs/PROGRESS.md` when a piece of work finishes.

## Before changing a module

- Read `specs/<module>.md`. If it still says "Not yet sliced", stop and ask for the slice; do not invent behaviour.
- Read the module's entries in `contracts/`. The contract is written first; code follows it.
- Stay inside the module's folder. If you need something from another module, use its public entry point
  (`index.ts` / `__init__.py`) or ask for the interface to be extended.

## Hard rules

- Tenant context comes only from the validated token claim `eurus.tid`. Never read a tenant from a header, query or body.
- Only `apps/ai/eurus_ai/modules/gateway` may import a model-provider SDK. Everything else asks the gateway for a model class
  (`chat.frontier`, `chat.standard`, `chat.fast`, `reasoning`, `vision`, `judge`, `classify`, `embed.default`,
  `embed.multilingual`, `rerank.default`, `ocr`), never a model ID.
- One owning module per table. Do not write to another module's tables.
- Errors are RFC 9457 `application/problem+json` with a code `EUR-<AREA>-nnnn`.
- IDs are UUIDv7. JSON fields are camelCase; PostgreSQL columns are snake_case.
- No secrets, real credentials or real personal names in the repository.
- Commits and pull requests carry no co-author trailer and no AI attribution. Commit under the repository owner's git identity only.
- Work on a branch and open a pull request. `main` is protected; never push to it directly.

## Before you open a pull request

Run the `pre-pr-review` skill (`.claude/skills/pre-pr-review`).

## Before you finish

```sh
npm run check:boundaries && npm run build && npm test
cd apps/ai && uv run ruff check . && uv run pytest -q
```

All of these must pass. Report failures as they are.
