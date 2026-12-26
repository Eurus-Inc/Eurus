# Conformance cases

The control plane (TypeScript) and the AI plane (Python) implement the same security and wire rules twice. Two
implementations drift unless something forces them to agree, so the rules are written here once, as data, and **both
apps' test suites run every case** (decision 0015, D-5g):

- `apps/control/src/conformance.test.ts`
- `apps/ai/tests/test_conformance.py`

A new rule is added as a case here first; both apps must then pass it.

| File | One case is | Checked |
|---|---|---|
| `tokens.json` | a change to a valid base token, the organisation's state, or the key source | HTTP status, error code, `Retry-After` present |
| `request-id.json` | an incoming `X-Request-Id` value | kept as sent, or replaced by a new UUIDv7 |
| `problem.json` | an error a request provokes | the body's members, `type`, `code`, content type |
| `outbox.json` | a sequence of outbox protocol steps on one delivery | the delivery's state, attempts and whether the handler's effect committed |

## How a runner reads `tokens.json`

- Each app mints tokens with its own throw-away ES256 key, so no key is stored here.
- `claims` are merged into the base claims; a value `null` removes the claim. Times are written as
  `"now"`, `"now+600"` or `"now-7200"` (seconds). `"$nowText"` is the current time as a JSON string (not a number),
  and `"$orgIdNewline"` is the organisation's id followed by a newline.
- `sign`: `"other_key"` signs with a different ES256 key than the app trusts; `"hs256"` signs with a shared secret
  (the attack where a public key is used as an HMAC secret); `"none"` sends an unsigned token.
- `authorization` replaces the whole `Authorization` header (`null` sends none).
- `org`: the state of the organisation the token names: `active` (default), `disabled`, `missing`, `other_id` (the
  key exists with a different id).
- `keys`: `"unavailable"` means the app is configured with a key-list URL that cannot be reached and has nothing cached.
- `route`: `"tenant"` (default) is a route every tenant member may call (control: `GET /api/v1/orgs/current`, AI:
  `GET /api/v1/ai/context`); `"platform"` is `GET /healthz/ready/details` (PlatformAdmin on a platform token).

## How a runner reads `outbox.json`

Steps act on one event and one consumer named by the runner. `paths` says which delivery paths a case covers: the
control plane runs only `short` cases (it has no lease path); the AI plane runs all of them. See the step list in
that file and the protocol in `contracts/events/README.md`.
