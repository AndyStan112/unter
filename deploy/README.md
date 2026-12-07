# Deployment on the shared K3s host

Unter uses the existing `andy@ssh.windogs.win` cluster and Caddy proxy. It does not
bootstrap another cluster or modify Cube Studio's Flux resources, namespace,
credentials, database, images, PVCs, or NodePort.

- Namespace: `unter`, with resource quota, private service accounts, and default-deny
  network policies. Only explicit intra-application paths, DNS, agent HTTPS egress,
  mailer SMTP egress (public addresses, ports 465/587) and Caddy ingress are allowed. The
  worker/core databases are not reachable from Cube Studio pods. The agent's public HTTPS
  egress permits external APIs, not just OpenAI; it does not grant private-network access.
- Only the gateway and the MCP server reach `core`. The MCP server holds only the GET-only
  `READER` login; the agent, mailer and worker have no route to `core`.
- Quota: the pods' CPU limits add up to 7.25 of the 8 allowed. A new pod needs a quota or
  limit change; `services/python/tests/test_deploy_manifests.py` fails otherwise.
- Persistent volumes: 4 GiB PostgreSQL, 2 GiB RabbitMQ, using existing local-path storage.
- Database accounts: separate passwords and databases for core, agent and activity. The
  mailer uses the agent's account to record email delivery in the agent database.
- Flux resources: `unter` in `flux-system`, reading this public repository's
  `deployments` branch without a deploy key.
- Images: `ghcr.io/andystan112/unter-core` and `unter-python`, pinned to source SHA.
- Private gateway NodePort: `172.22.0.1:30574`, distinct from Cube Studio's `30573`.
  Existing K3s configuration restricts NodePorts to the Docker bridge.
- Public hostname: `https://unter.windogs.win`, routed by the block in `deploy/Caddyfile`.

## Initial setup

1. Push `main` and wait for the `release` workflow. Verify both GHCR packages are
   publicly pullable. If GitHub creates one as private, make it public once.
2. Run `scripts/bootstrap-deploy.sh` from the checkout. It automatically reads the
   local ignored `.env`, creates only the Unter namespace and Secret, then applies
   Unter's Flux source and reconciliation resource. Secret values travel only over
   SSH stdin and are never put in shell arguments or tracked files.
3. Wait for Unter workloads to become ready. Validate through the private endpoint
   from the Caddy container before changing public routes.
4. Run `uv run --project services/python python scripts/configure-caddy.py`. It
   checks the private gateway, backs up the existing Caddyfile, appends only Unter,
   validates inside `windogs-proxy`, and reloads, restoring the original on failure.
   Check Unter and Cube Studio afterward.

Existing cluster-admin access is through `/home/andy/.kube/cube-studio.yaml` on the
server. Its filename identifies the original bootstrap, not shared application
configuration. No credential from that file is copied into this repository.

## Clerk and Stripe on the public domain

Configure a Clerk instance for `unter.windogs.win`. Under **Sessions →
Customize session token**, add `{"email": "{{user.primary_email_address}}"}`:
roles are matched by email, and without the claim nobody but approved requests
gets driver or administrator access. Put the bootstrap administrators' emails in
`CLERK_ADMIN_EMAILS` (and any pre-approved drivers in `CLERK_DRIVER_EMAILS`),
separated by spaces. Everyone else signs up, asks for access in the ride app, and
an administrator approves or revokes it under **Access requests** in the dashboard.

The gateway sets `CLERK_REQUIRED=true`: if the Clerk key is ever missing, the API
answers 503 to everyone instead of falling back to the admin basic-auth login.
Only `/mcp` still uses that login, for MCP clients that can't sign in with Clerk.

For a production Clerk instance, add its DNS records in Cloudflare as **DNS only**
(grey cloud), and set up your own Google OAuth client under **SSO connections**:
production instances don't share Clerk's development Google credentials.

In the Stripe sandbox, open Workbench and create an HTTPS snapshot webhook for
`https://unter.windogs.win/api/stripe/webhook` with
`checkout.session.completed` and `checkout.session.expired`. Use the API
test API key and webhook signing secret from that sandbox. The public gateway
rejects live keys and live webhook events.

From a trusted machine with Kubernetes access, put the Clerk publishable key,
the two role lists, the Stripe API key, and the signing secret in a private
env file outside the checkout. Use the variable names above and
`CLERK_PUBLISHABLE_KEY`, `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`. Keep the
email lists here, not in tracked files: this repository is public.
Create or update only the integration Secret:

```sh
kubectl -n unter create secret generic unter-integrations \
  --from-env-file=/path/to/private/unter-integrations.env --dry-run=client -o yaml \
  | kubectl -n unter apply --server-side --field-manager=unter-integrations -f -
kubectl -n unter delete pod -l app=gateway
kubectl -n unter wait --for=condition=Ready pod -l app=gateway --timeout=180s
```

The gateway sets the Clerk origin and Checkout return origin to
`https://unter.windogs.win`. See [Clerk production setup](https://clerk.com/docs/guides/development/deployment/production)
and [Stripe webhooks](https://docs.stripe.com/webhooks).

## Secrets and future changes

`uv run --project services/python python scripts/sync-secrets.py` copies credentials
from the local `.env` into the existing Unter Secret. It does not generate replacement
values. Environment settings load when a pod starts, so after a change delete the
affected pods (`kubectl -n unter delete pod -l app=<name>`) and let their deployments
recreate them. Routine CI/Flux releases preserve the existing Secret.

Don't use `kubectl rollout restart`. It changes the pod template, which Flux reverts
about a minute later, so the pods restart twice. The deployments use the `Recreate`
strategy, so each restart briefly returns 502 on the public site.

Database and RabbitMQ passwords are initialized on the first persistent-volume
startup. Changing them in `.env` later also requires rotating the corresponding
server-side account; simply replacing a Secret does not alter stored passwords.
Keep a secure copy of `.env` if you change machines. Never use `docker compose config`
or unrestricted pod environment dumps in public logs: they can resolve secrets.

Edit manifests directly, or regenerate them with
`uv run --project services/python python scripts/generate-manifests.py`. Review the
result before committing. The generator has no secret inputs.

## Upgrading to the surge & incentive report release

This release adds the read-only `READER` login, the `/stats` endpoints (Flyway `V7`, an index),
the report pipeline, its agent tables (`agent_0002`–`agent_0004`) and the `mailer` deployment.
Order matters, because pods won't start while a Secret key they need is missing:

1. **Before merging to `main`:** add `READER_USERNAME`/`READER_PASSWORD` to the local `.env`
   (`scripts/init-env.py` fills missing values) and, if reports should be emailed,
   `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY`, `SMTP_USER`, `SMTP_PASSWORD`, `MAIL_FROM`.
   Then run `scripts/sync-secrets.py`. The SMTP keys are optional: without `SMTP_HOST` the
   mailer records reports as `not_configured` and sends nothing.
2. **Release:** merge to `main`. Flux applies the new manifests. On start, core runs `V7`
   and the agent runs `agent_0002`–`agent_0004`; all are additive. The mailer may log
   requeues until the agent has migrated; that resolves itself.
3. **Verify** (from the server, through the gateway with the admin login):
   - `GET /api/schedule` shows `window_hours` and `recipients`.
   - The MCP tools list is `list_zones`, `zone_demand`, `zone_flows`, `offer_stats`,
     `driver_supply`, `active_rules`, `zone_snapshot`.
   - After a run, `GET /api/reports` lists the report with `published: true` and a
     `delivery` status (`sent`, `not_configured` or `skipped`).
   - In RabbitMQ, the queues `unter.reports` and `unter.reports.retry` exist.
4. **Settings:** set the window and recipients under **Schedule & runs**, then enable the
   schedule. It stays disabled until someone does.

**Rolling back** to the previous image is safe for the database: the new agent tables and the
core index are additive, and older code ignores them. The `mailer` deployment and its queues
stay until the manifests are rolled back too. Emails already sent can't be recalled.

## Upgrading to the rider discounts release

This release adds automatic rider discounts and the rider report
([rider-discount-plan.md](../docs/rider-discount-plan.md)):

- **core:** Flyway `V11` (rider usage, with a backfill from completed trips, and the fare before
  discount on trips) and `V12` (the discount policy, grants and job runs). The discount job runs
  every 10 minutes, the first time 30 seconds after core starts. Also new: the stats and policy
  endpoints.
- **agent:** `agent_0006` (report kinds) and the rider report.
- **MCP server:** five read-only rider tools.
- **mailer:** the rider email.
- **worker:** the push for a new grant.
- **dashboard:** the Discounts page.
- **ride app:** discounts and discounted estimates.

**Nothing to prepare:** no new Secret keys, services, queues, network paths or quota. Everything
the discounts need is in the `discount_policy` table. `test_deploy_manifests.py` confirms the
manifests are unchanged.

**Discounts start on their own.** The first policy version is enabled, with a 5000 RON monthly
budget. About 30 seconds after the new core starts, it grants:

- loyalty discounts for the current month to riders who spent at least 150 RON last month
- win-back discounts to riders whose last ride was 30 to 90 days ago

Riders with notifications on get a push. To stop new grants, turn the policy off on the
**Discounts** page. Grants already made keep their terms until they end or are used up.

1. **Release:** merge to `main`. All services ship in the same images and Flux applies them
   together. On start, core runs `V11`/`V12` and the agent runs `agent_0006`. All of them are
   additive. Trips accepted before the release keep a null `fare_before_discount`, and the apps
   show their `price` instead.
2. **Verify** (from the server, through the gateway with the admin login):
   - `GET /api/discount-policy` returns version 1, `enabled: true`, `monthly_budget_ron: 5000`.
   - Within a minute of core starting, `GET /api/stats/discounts` shows `latest_run`, and
     `budget.this_month.reserved` covers the grants it made.
   - The MCP tools list adds `rider_cohorts`, `discount_activity`, `discount_budget`,
     `discount_policy` and `rider_snapshot` to the seven zone tools.
   - `GET /api/schedule?kind=riders` exists and is disabled. Run it once with **Run rider report
     now** under **Schedule & runs**. The report appears under **Reports → Riders**, with a
     `delivery` status.
3. **Settings:** set the rider report's window (days, default 7) and recipients under **Schedule &
   runs**, then enable it. It runs Mondays at 08:00 UTC by default, and stays disabled until
   someone enables it. Review the discount policy on the **Discounts** page; each save creates a
   new version.

**Rolling back:**

- **Stop new grants first:** turn the policy off on the **Discounts** page.
- **core:** `V11`/`V12` are additive, and the previous core ignores them. It charges the full
  fare, so unused grants simply wait. There are two catches:
  - A discounted trip that was accepted before the rollback and completes after it pays the
    driver the discounted `price`, not the full fare. Roll back when no discounted trip is in
    progress, or correct those drivers' earnings afterwards.
  - The previous core doesn't keep `riders.last_completed_at` and `completed_trips` up to date.
    Before rolling forward again, re-run `V11`'s backfill in the core database, so riders who rode
    in between aren't treated as inactive:
    ```sql
    UPDATE riders r SET last_completed_at = t.last, completed_trips = t.n
    FROM (SELECT rider_id, max(completed_at) AS last, count(*) AS n
          FROM trips WHERE status = 'COMPLETED' GROUP BY rider_id) t
    WHERE t.rider_id = r.id;
    ```
- **agent:** the previous agent doesn't know `agent_0006` and won't start on a database at that
  revision. With the new image still running, run
  `python -m unter.migrate downgrade agent_0005` in the agent pod, then restore the previous
  manifests at once. A restart in between upgrades the database again. The downgrade deletes rider
  reports and their deliveries; rider runs stay in the history.
- **worker and mailer:** no migrations. The previous worker sends no push for grants. The previous
  agent makes no rider reports, so the previous mailer never receives one.

## Rollback and persistence

Restore a previous manifest snapshot on `deployments` to roll back a release. Flux
applies it without triggering a build. The next successful `main` release replaces
that snapshot. Database migrations require their own rollback plan.

Do not delete the namespace or PVCs to roll back application code. Stateful data
lives on this single server and is not highly available. For this seeded skeleton,
no backup CronJob is installed; add database backups before storing valuable data.

## Schema migrations

The core service uses Flyway. Agent and worker run their own Alembic migration
chains before starting. Their first tracked revisions validate and adopt the
original unversioned tables, preserving existing rows and schedule settings.
No manual stamp or database recreation is required. A mismatch prevents startup
and rolls back schema/version changes. Each Python database has its own
`alembic_version`; core retains `flyway_schema_history`.

See [database migrations](../docs/database-migrations.md) for operational commands
and compatibility/rollback details. CI tests fresh installs and legacy adoption
before publishing images. Secrets and database ownership stay unchanged.

## Ride earnings, routing and push upgrade

Deploy core V8–V10, agent `agent_0005` and activity `activity_0002` together with the new gateway/UI.
All migrations run at startup. Core backfills only stored historical fares, with zero old bonus.
Core needs public HTTPS egress for OSRM, gateway for Photon, and worker for browser push providers;
the generated `external-https` policy provides this without allowing private-network access.
MCP/agent still cannot write to core. Provider base URLs are configurable in the core/gateway
manifests (regenerate consistently); no paid map or payment credential is needed.
The worker generates one persistent VAPID identity in its own database. Include that database in
backups and preserve it across restarts. No Secret synchronization is required for push.
Existing approval intents are retried by the gateway after restart; legacy proposals with ambiguous
duplicates stop for operator reconciliation. Mock balances are never external payment accounts.
