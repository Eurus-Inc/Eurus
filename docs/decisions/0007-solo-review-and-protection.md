# 0007. Branch protection and automatic review for a solo owner
Status: accepted · Date: 2026-11-13

## Context
`main` must be protected, but GitHub does not let an author approve their own pull request, and there is one author.

## Decision
`main` requires a pull request and passing status checks (`node`, `python`, `secrets`, `dependencies`) with **0 required approvals**. Review is automated in layers: CI (boundaries, build, tests, lint), a security workflow (secret scan and dependency audit, also weekly), Dependabot with auto-merge for minor and patch updates (removed on 2026-12-24 at the owner's request: it changed the AI image from Python 3.12 to 3.15 without anyone choosing it; dependency updates are now made by hand), and a local `pre-pr-review` skill that reviews the diff against the repository rules and fixes findings before each pull request. Hooks in `.claude/settings.json` block pushes to `main`, force pushes and commit attribution lines. Raise approvals to 1 when a second person joins.

## Consequences
The author can merge once checks are green, so correctness rests on the tests and checks. An AI reviewer running on GitHub was not added: it needs an API key and its comments would appear under a bot account.

## Alternatives considered
- Require 1 approval: blocks every merge for a solo owner.
- A second account as approver: possible, but adds an account to manage for little benefit.
