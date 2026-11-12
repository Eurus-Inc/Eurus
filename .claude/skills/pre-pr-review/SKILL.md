---
name: pre-pr-review
description: Review and fix the current branch before opening a pull request in this repo. Runs the checks, reviews the diff against the Eurus rules, fixes what it finds, then commits and pushes the branch. Use before every pull request.
---

# Pre-PR review

Run this on a feature branch before opening a pull request. Never run it on `main`.

## Steps

1. **Guard.** If the current branch is `main`, stop and ask to create a branch. Run `git fetch origin` and diff against `origin/main`.
2. **Run the checks.** `npm run check:boundaries && npm run build && npm test`, then in `apps/ai`: `uv run ruff check . && uv run pytest -q`. Fix failures caused by the diff. Report anything that was already failing on `main` instead of fixing it silently.
3. **Review the diff** (`git diff origin/main...HEAD`) against `CLAUDE.md` and the checklist below. Read the surrounding code, not just the changed lines.
4. **Fix.** Fix every confirmed problem inside the scope of the branch. Do not refactor unrelated code. For each fix, re-run the checks that cover it.
5. **Report.** Give a short list: what was found, what was fixed, what was left and why.
6. **Commit and push the branch** only if there is something to commit. Use the user's git identity and add no `Co-Authored-By` line and no AI attribution of any kind. Never push to `main`. End by printing the pull-request link `https://github.com/Krsna7/Eurus/pull/new/<branch>`.

## Review checklist

- **Tenancy:** the tenant comes only from the validated token. No `orgKey` read from a header, query or body. Repositories take a `TenantContext`.
- **Gateway rule:** no model-provider SDK imported outside `apps/ai/eurus_ai/modules/gateway`; callers ask for a model class, never a model ID.
- **Module boundaries:** modules are imported only through `index.ts` / `__init__.py`; no writes to another module's tables.
- **Contracts:** a changed endpoint or event has a matching change in `contracts/`. Errors are RFC 9457 problem+json with an `EUR-<AREA>-nnnn` code.
- **Safety:** no secrets, tokens or real personal data. No SQL built by string concatenation. Destructive tool actions require human approval.
- **Correctness:** unhandled errors, missing `await`, race conditions, off-by-one, unbounded queries or loops.
- **Tests:** new behaviour has a test, and the test fails without the change.

## Findings that need a decision

If a finding needs a product or design decision (not a code fix), do not guess. List it under "Needs a decision" in the report and leave the code unchanged.
