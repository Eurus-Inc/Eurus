# Third-party notices

Code in this repository that was adapted from another project. Each entry names the source, what was taken and what
changed. The file that holds the adapted code also says so in its header.

| Our file | Source project and file | What was adapted | What changed |
|---|---|---|---|
| `apps/control/src/chassis/outbox.ts` | LiteLLM, `litellm/repositories/accounting_delivery_repository.py` (`_CLAIM_FRESH`, `_FAILED`, `_BACKLOG`) | Delivery states (pending, applied, parked), claim order `(available_at, id)` with `FOR UPDATE SKIP LOCKED`, back-off `LEAST(300, 4 * 2^attempts)`, compare-and-set on `attempts` when recording a failure, the backlog query | One delivery row per (consumer, event); consumer registration; `PermanentError` parks at once; retention; rewritten in TypeScript for `pg` |
