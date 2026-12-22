---
name: new-module
description: Build one Eurus module (an MBD service) contract-first, from its spec slice to a tested, working module. Use when starting or extending a module in apps/control or apps/ai.
---

# Build a module

Argument: the module name, e.g. `dataset` or `retrieval`.

1. **Find it.** Control modules are in `apps/control/src/modules/<name>`, AI modules in `apps/ai/eurus_ai/modules/<name>`.
2. **Read the reference note.** Open `/Users/krishnan/Eurus/notes/steps/Step NN Resources.md` for this module's step (see `docs/BUILD-PLAN.md` section 5). List the open `D-NN` decisions it depends on and ask the owner to answer them before building. Code may be copied where the note says "copy allowed"; do not write where it came from (see CLAUDE.md).
3. **Read the slice.** Read `specs/<name>.md`. If it says "Not yet sliced", run the `slice-spec` skill first. Do not invent behaviour that the slice does not state.
4. **Contract first.** Add the module's endpoints to `contracts/openapi/control.yaml` or `ai.yaml`, its shared types to `contracts/schemas/`, and each event it publishes to `contracts/events/`. Show the contract diff before writing code.
5. **Build inside the module folder.** Layers: routes, then service, then repository. Take a `TenantContext` in every repository method. Cross-module calls go through the other module's public entry point only.
6. **Persistence.** Tables are owned by this module only. Write migrations that create tenant tables in schema `t_<orgKey>`. Every row carries `schemaVersion`.
7. **Test.** One contract test per endpoint (shape and error format), one tenant-isolation test (tenant A cannot read tenant B), and one end-to-end path. A new test must fail without the change.
8. **Finish.** Set the module's `status` in its info file (`in_progress` or `done`) and update `specs/<name>.md`. Then run the `pre-pr-review` skill.
9. **Stop for review.** Leave everything **uncommitted**. Give the owner a short walkthrough (what it does, what it does not do, files to read first, test results) and stop. Commit, push and add the `docs/PROGRESS.md` line only after the owner approves. Do not start another service.
