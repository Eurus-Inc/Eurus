---
name: pre-pr-review
description: Review and fix the current step before it goes to the owner. Runs the checks, reviews the diff against the Eurus rules and fixes what it finds, then stops for the owner's review. Use at the end of every step.
---

# Pre-PR review

Run this on a step branch (`step/NN-name`) when the step is built. Never run it on `main`.

## Steps

1. **Guard.** If the current branch is `main`, stop and ask to create a branch. Run `git fetch origin` and diff against `origin/main`.
2. **Run the checks.** `npm run check:boundaries && npm run build && npm test`, then in `apps/ai`: `uv run ruff check . && uv run pytest -q`. Fix failures caused by the diff. Report anything that was already failing on `main` instead of fixing it silently.
3. **Review the diff** (`git diff origin/main...HEAD`) against `CLAUDE.md` and the checklist below. Read the surrounding code, not just the changed lines.
4. **Fix.** Fix every confirmed problem inside the scope of the branch. Do not refactor unrelated code. For each fix, re-run the checks that cover it.
5. **Report.** Give a short list: what was found, what was fixed, what was left and why.
6. **Stop for the owner's review.** Leave the changes uncommitted. Only after the owner approves: commit with the owner's git identity (no `Co-Authored-By` line and no AI attribution of any kind), push the branch, never push to `main`, and print the pull-request link `https://github.com/Krsna7/Eurus/compare/<previous-step-branch>...<branch>?expand=1` (or against `main` when the previous step is merged).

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
