# 0004. Three environments: dev, civic, prod; build once, promote
Status: accepted · Date: 2026-11-13

## Context
The owner needs `dev`, `civic` and `prod`, with CI/CD in GitHub.

## Decision
Every push to `main` runs CI, builds three images tagged with the commit SHA and deploys to `dev`. `civic` and `prod` are deployed by hand with the `deploy` workflow, using an image tag already tested in `dev`; images are never rebuilt for promotion. Each environment is one host running Docker Compose, reached over SSH. An environment without a configured host is skipped with a warning. `civic` is treated as a dedicated environment for the Civic client (an assumption to confirm).

## Consequences
Simple to run and to roll back (redeploy an earlier tag). On GitHub Pro, required approvers on `prod` are not available for private repositories, so the person who can start the workflow is the gate. Moving to Kubernetes later changes only the deploy workflow.

## Alternatives considered
- Kubernetes or a managed container service now: more cost and setup than the demo needs.
