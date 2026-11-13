# 0009. Build service by service, with a review gate after each
Status: accepted · Date: 2026-11-13 · Supersedes the weekly calendar in version 0.1 of the build plan

## Context
The first core slice was built as one large branch (about 5,700 lines across both apps, contracts, tools and the end-to-end script).
It worked and had been reviewed by a fresh reader, but the owner could not review it in pieces, and mixing services made it hard to see
what each one does. The build plan also scheduled several modules per calendar week, which does not match a pace set by review.

## Decision
- A step is one service (or one chassis area), on its own branch `step/NN-name` and its own pull request. Never two services in a step.
- Each step ends with a review gate: the changes are left uncommitted, the builder gives a short walkthrough and stops. The owner reviews the
  diff in the IDE; only after approval is it committed, pushed and opened as a pull request. The next step does not start on its own.
- Pull requests are stacked: a step's base is the previous step's branch until that one merges, then it is changed to `main`.
- The build plan is an ordered list of steps with checkpoints, not a calendar.
- The existing large branch is archived as the tag `archive/core-walking-skeleton` and re-cut into ten single-service steps (steps 1-10),
  each from the previous step's tip. The remote branch is deleted after all ten are merged.
- Parallel agents are used for reading and independent review only, never to build two services in one step.

## Consequences
Every review is small and about one thing. The pace now depends on how fast steps are reviewed, which is the intended limit.
The cost is more pull requests and some re-cutting work for steps 1-10 (tests that reached later services only through the API
get small unit tests instead). Review edits to an early step carry forward because each step is cut from the previous reviewed tip.

## Alternatives considered
- Merge the large branch after one review: fastest, but it is the mixed review the owner did not want.
- Discard and rebuild step by step: slowest, and throws away tested code.
- Keep the calendar with single-service slots: keeps a schedule that review speed would break.
