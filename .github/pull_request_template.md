## What changed and why

## Checks

- [ ] `make check` and `make test` pass locally
- [ ] Contract files in `contracts/` updated first, if an API or event changed
- [ ] The module's `specs/<module>.md` matches what was built
- [ ] No tenant read from a header, query or body; no provider SDK outside the gateway module
- [ ] No secrets or real personal data added
