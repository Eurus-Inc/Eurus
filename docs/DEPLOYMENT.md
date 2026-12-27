# Environments and pipelines

## Review automation

| Check | Where | Blocks merging |
|---|---|---|
| Boundary check, build, tests, lint | `ci` workflow, every pull request | Yes, once added as required checks |
| Leaked secrets, vulnerable dependencies | `security` workflow, every pull request and weekly | Yes, once added as required checks |
| Dependency updates | Done by hand when needed; there is no automatic update bot (Dependabot was removed on 2026-12-24) | Same checks apply |
| Review of the diff against the Eurus rules, with fixes | `pre-pr-review` skill, run locally before each pull request | No (run by the author) |

Branch protection for a solo owner: require a pull request and the status checks, and set required approvals to **0**.
GitHub does not let an author approve their own pull request, so a required approval would block every merge.
Raise it to 1 when a second person joins.

## Environments

| Environment | Purpose | How it is deployed |
|---|---|---|
| `dev` | Latest `main`, for daily integration | Automatically, on every push to `main` |
| `civic` | Dedicated environment for the Civic client | Manually, by choosing an image tag |
| `prod` | Production | Manually, by choosing an image tag, after reviewer approval |

Each environment is one host running the stack in `deploy/compose/docker-compose.deploy.yml`:
web (Caddy), control, ai-migrate, ai-api, ai-worker, PostgreSQL, Neo4j, Redis and MinIO.

`ai-migrate` is the AI plane's migrate job (decision 0015): it applies the AI tables of every tenant and exits.
`ai-api` and `ai-worker` start only after it succeeded. The AI containers run with a read-only root file system, as
user 10001, from an image whose Python base is pinned by digest. `ai-api` needs the same `EURUS_PLATFORM_OIDC_ISSUER`
and `EURUS_PLATFORM_OIDC_JWKS_URL` as the control plane. Until real model providers arrive (step 11), set
`EURUS_MODEL_GATEWAY_TEST_ADAPTERS=1` in `dev`'s `.env` so answers come from the offline `local` provider; `civic` and
`prod` refuse to start with it (decision 0016), so there every model call fails visibly with `EUR-LLM-0001` until then.

## Pipelines

| Workflow | Trigger | What it does |
|---|---|---|
| `ci` | Every pull request | Boundary check, build, tests (Node and Python, both against PostgreSQL), lock-file check, the shared conformance cases |
| `release` | Push to `main` | Runs `ci`, builds the three images once, pushes them to the GitHub container registry tagged with the commit SHA, deploys to `dev` |
| `deploy` | Manual, or called by `release` | Deploys one image tag to one environment and checks `/healthz/ready` |

Images are built once and promoted: the tag tested in `dev` is the tag deployed to `civic` and `prod`.

**Promote a release:** Actions → `deploy` → Run workflow → choose the environment and paste the full commit SHA.

**Roll back:** run `deploy` again with the previous commit SHA.

## One-time setup in GitHub

Repository → Settings → Environments. Create `dev`, `civic` and `prod` (GitHub also creates each one the
first time a deployment to it runs). On each environment set:

| Kind | Name | Value |
|---|---|---|
| Variable | `DEPLOY_HOST` | Host name or IP address of the environment's server |
| Variable | `DEPLOY_USER` | SSH user on that server, member of the `docker` group |
| Variable | `DEPLOY_KNOWN_HOSTS` | Output of `ssh-keyscan <host>`, after checking the fingerprint |
| Secret | `DEPLOY_SSH_KEY` | Private key of a deploy-only SSH key pair, one pair per environment |

Until `DEPLOY_HOST` is set, the deploy job for that environment finishes with a warning and deploys nothing.

Protection to add:

- `prod`: required reviewers; deployment branches limited to `main`.
- `civic`: deployment branches limited to `main`.
- Branch `main`: require a pull request and the `ci` checks before merging.

Environment protection rules on a private repository need a paid GitHub plan.

## One-time setup on each server

1. Install Docker Engine with the Compose plugin.
2. Create `/opt/eurus`, owned by the deploy user, and add the deploy public key to that user's `authorized_keys`.
3. Create `/opt/eurus/.env` (mode 600). Use different passwords in every environment:

   ```
   EURUS_ENVIRONMENT=dev
   EURUS_SITE_ADDRESS=dev.eurus.example
   POSTGRES_PASSWORD=<generated>
   NEO4J_PASSWORD=<generated>
   MINIO_PASSWORD=<generated>
   EURUS_CONTROL_CURSOR_SECRET=<generated, at least 32 characters>
   EURUS_PLATFORM_OIDC_ISSUER=<the sign-in provider's issuer URL>
   EURUS_PLATFORM_OIDC_JWKS_URL=<the sign-in provider's public-key (JWKS) URL>
   EURUS_CONTROL_TRUSTED_PROXIES=<address or subnet of the web (Caddy) container>
   EURUS_MODEL_GATEWAY_ANTHROPIC_API_KEY=
   EURUS_MODEL_GATEWAY_OPENAI_API_KEY=
   EURUS_MODEL_GATEWAY_GEMINI_API_KEY=
   ```

   Set `EURUS_SITE_ADDRESS` to the environment's domain name for automatic HTTPS, or leave it out for plain HTTP on port 80.
4. Open ports 80 and 443 to users, and port 22 to GitHub Actions runners only as far as your network allows.

Application secrets stay in `/opt/eurus/.env` on the server. They are never stored in the repository.
The control plane checks its settings at start-up and refuses to run if any is missing, weak or a development value;
the error lists every problem at once (`apps/control/src/chassis/config.ts`).

## Not yet in place

- Database backups and restore.
- Keycloak in deployed environments (added with sign-in, step 12 of the build plan).
- Database migrations as a deploy step (added with the first tables).
