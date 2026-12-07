# Unter

A deliberately small distributed application: seeded PostgreSQL rows, a Java API,
RabbitMQ events, a Python worker and read-only MCP server, an Agno agent that proposes
surge rates and driver incentives in a report, and an
admin website and an installable passenger/driver PWA.

## Passenger and driver PWA

Open `/ride/` on the same origin as the gateway (locally, <http://localhost:5180/ride/>).
The responsive React / Material UI PWA has passenger and driver modes, with separate profiles
remembered in browser local storage. Use two browsers or devices to try both sides:
create a driver, choose a zone or enable live GPS, go online, then create a passenger
and request a trip. The driver can accept or decline, confirm pickup and complete;
the passenger can follow progress and cancel before pickup. Keep the driver app
open: it polls every 2.5 seconds and sends location roughly every 7.5 seconds.

With Clerk configured, passengers, drivers, and operators sign in with individual accounts.
The gateway checks roles and ride ownership. Pickup and destination can be searched by address,
selected from zone centers or pinned on the interactive map. Road routes show distance,
estimated travel time and step-by-step directions. Pickup ETAs use fresh driver positions.
Estimates exclude live traffic.

## Earnings and payments

The passenger pays the discounted fare through Stripe Checkout after the ride. Unter keeps 10%
of that fare and records the remaining amount as driver earnings. Any incentive bonus active at
acceptance is locked separately. Completion records earnings once even when retried. Cancelled
and unmatched rides earn nothing. Drivers can see their earnings and trip history. Existing
completed rides keep their recorded earnings. Driver transfers are handled outside Unter.

Report approval is atomic in core under a permanent `(report_id, proposal_id)` key. Replays return
the same proposal, including after expiration. The gateway reconciles interrupted approvals every
15 seconds; failures are visible with a retry action. Existing partial approvals are adopted when
unambiguous. The agent never calls core or applies its own proposals.

## Maps, location and notifications

`ROUTING_URL` selects an OSRM-compatible backend (default `https://router.project-osrm.org`);
`GEOCODING_URL` selects Photon (default `https://photon.komoot.io`). Address searches are explicit,
throttled and cached, biased towards Timișoara. Routes have bounded caches and timeouts; moving
driver routes refresh at most every 10 seconds. Public demo providers have no availability guarantee;
configure your own providers for significant traffic. Search/route coordinates go to those providers.
See [Photon](https://photon.komoot.io/) and [OSRM](https://project-osrm.org/docs/v5.24.0/api/).

Enable notifications separately for the profile receiving alerts on a device. Web Push delivers
ride offers and passenger status updates through the PWA service worker, including while the app
is closed. It requires HTTPS (or localhost), browser permission, and installation on iPhone.
The activity database persists the VAPID identity, subscriptions and deduplicated retry queue;
no third-party API key is needed. Keep that database backed up: replacing the identity requires
resubscribing devices. Invalid subscriptions are removed, expired offers are not displayed, and
notification payloads contain no credentials or detailed trip data. A passenger is also notified when
core grants them a discount (it expires after 24 hours, or when the discount ends if that is sooner);
the ride app shows active discounts and the discounted fare estimate. Delivery remains best-effort;
phone/browser policies can delay notifications.

Live GPS requires the app to remain active. Drivers can request screen wake lock; phones may still
suspend background GPS. Stale positions are shown and dispatch excludes drivers without a location
updated within two minutes. True continuous background tracking requires a native app.

## Start locally

Prerequisites: Docker Compose and [uv](https://docs.astral.sh/uv/).

```sh
test -f .env || cp .env.example .env
# Set OPENAI_API_KEY in your editor. Never commit .env.
UV_CACHE_DIR=/tmp/unter-uv-cache uv sync --project services/python --frozen
UV_CACHE_DIR=/tmp/unter-uv-cache uv run --project services/python python scripts/init-env.py
docker compose up -d --build
```

On Windows (PowerShell):

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Set OPENAI_API_KEY in your editor. Never commit .env.
$env:UV_CACHE_DIR = "$env:TEMP\unter-uv-cache"
uv sync --project services/python --frozen
uv run --project services/python python scripts/init-env.py
docker compose up -d --build
```

Open <http://localhost:5180> for the dashboard or <http://localhost:5180/ride/> for the PWA. The data requests ask for the `ADMIN_USERNAME` and
`ADMIN_PASSWORD` from `.env` once; the browser reuses Basic Auth on this origin.
Static web assets are public and contain no application data or credentials.
All data, administration and MCP access require authentication. Only `/ride/` is installable and caches its static shell. Ride actions require a
connection; last-known status is labelled offline. The dashboard has no manifest or
active service worker. Existing dashboard workers retire on the next online visit.

`.env` is the local source for credentials. `init-env.py` fills missing passwords,
preserves existing values, and restricts permissions to the owner. Compose loads
only the environment settings each container needs; only the agent gets the model
API key. Database and broker ports are never published to the host.

The default model is `gpt-5-nano`, selected for its low token prices and verified
account access. It is currently marked deprecated by OpenAI; the name is configurable
through `OPENAI_MODEL`. Pricing references: [Nano](https://developers.openai.com/api/docs/models/gpt-5-nano),
[Luna](https://developers.openai.com/api/docs/pricing). A valid API key can still lack
billing credit: the first real run verifies paid inference, not just key validity.

Use `AGENT_MODE=fake docker compose up -d` to test the real MCP/database integration
without calling OpenAI. Fake results are explicitly labelled in the dashboard.
For Python hot reload (requires Node 22.12+ to build the frontend):

```sh
npm ci --prefix frontend
npm --prefix frontend run build
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
```

For frontend hot reload, run `npm --prefix frontend run dev` and open
<http://localhost:5173>; API requests proxy to the gateway on port 5180.
See [frontend/README.md](frontend/README.md) for the theme, routes, map and source layout.

Edit Java sources and run `docker compose up -d --build core` to rebuild that service.

## What to try

- Overview displays the three seeded zones through the Java API.
- **Run report now** (Overview or Schedule & runs) builds a surge and incentive report: it reads the
  `zone_snapshot` MCP tool for the configured window (default 24 h), fixed rules
  compute the proposals and their numbers, and the model only writes the reasons and a
  summary (`AGENT_MODE=fake` uses template text and makes no model call). The report is
  stored in the agent's own database (`GET /api/reports`) and a `report.ready` event goes
  to RabbitMQ through the agent's outbox. The window and email recipients are set with
  **Schedule & runs** (`PUT /api/schedule`: `window_hours`, `recipients`). The mailer emails it to the
  recipients through `SMTP_*` (see `.env.example`); with `make dev`, Mailpit catches the
  emails at http://localhost:8025. Each report in `GET /api/reports` shows its delivery
  state. Nothing is written to `core` by the agent. See [docs/surge-incentive-agent-plan.md](docs/surge-incentive-agent-plan.md).
- **Reports** lists each report: summary, proposals with their reasons, delivery state
  and zone metrics. **Approve** (after a confirmation) creates and approves the proposal
  in core through the gateway, under your admin login, with the numbers from the stored
  report (the browser only names the proposal). That creates the surge rule or driver
  incentive. **Reject** only records the decision. Each proposal can be decided once;
  expired ones can't be approved.
- **Rider report** (**Run rider report now** under Schedule & runs; **Reports → Riders**): it reads
  the `rider_snapshot` MCP tool for `window_days` (default 7), runs fixed checks that raise warnings
  (budget pace, budget blocking, loose tier thresholds, unused win-back discounts, binding caps,
  reservation slack, policy off), and the model only writes the summary. It proposes nothing: core
  applies rider discounts on its own (see [docs/rider-discount-plan.md](docs/rider-discount-plan.md)).
  It has its own schedule (disabled by default, Mondays 08:00) and recipients, and its own email
  layout. The API is `POST /api/run?kind=riders`, `GET`/`PUT /api/schedule?kind=riders` and
  `GET /api/reports?kind=riders`; without `kind`, these endpoints mean the zone report.
- **Discounts** shows this month's discount budget (budget, reserved, spent, remaining, projected)
  and the discount policy. Saving asks for confirmation with the old and new values, then creates a
  new policy version in core (`PUT /api/discount-policy`). Grants already made keep their terms.
- Edit the five-field cron expression, IANA timezone and enabled switch, then save.
  Schedules are stored in the agent's database and start disabled. The Python
  scheduler runs alongside Agno; it polls every five seconds and skips missed slots.
  A database lock serializes manual and scheduled executions, of both kinds, and both
  share the daily run limit and the 30-second gap. A slot that finds another run in progress
  waits and runs right after it. Changes apply to future slots; disabling does not cancel a
  run already started.
- Run history shows trigger source, model, fake/live mode, status, actual tool calls,
  response and safe error category. Inference failures are not retried automatically.
- **Proposals** shows what is in core, including proposals approved from reports. A test
  proposal (without a type) exercises the Java transactional outbox → durable RabbitMQ
  queue → deduplicating activity worker; approving it only records the decision.

Every trigger shares a 30-second cooldown, one-running-at-a-time lock, 100-second
run timeout, a hard two-model-request limit, 4,000 output-token cap per model call, and a default
30-runs-per-UTC-day limit (failed attempts count too). A report run makes one MCP call and
at most one model request, with no tools; none when no zone needs a proposal. No free-form paid prompt endpoint is
exposed. Limits bound usage; they are not a provider-side dollar budget.

## Services

| Service | Implementation | Owns |
| --- | --- | --- |
| core | Java 21 / Spring Boot | core database, seeded rows, proposals, outbox |
| worker | Python / aio-pika / FastAPI | activity database built from RabbitMQ events |
| mcp | Python / FastMCP | read-only zone and rider analytics tools calling core with the READER login |
| agent | Python / Agno / FastAPI / croniter | agent database, cron schedule, run history, reports, report outbox |
| mailer | Python / aio-pika / smtplib | emails each `report.ready` (queue `unter.reports`); records delivery state in the agent database |
| gateway | Python / FastAPI + React / Material UI dashboard and ride PWA | one browser entry point and auth |
| postgres | PostgreSQL 17 | separate core, agent and activity databases/accounts |
| rabbitmq | RabbitMQ 4 | durable topic exchange, worker queue, mailer queue + retry queue |

Public routes: `/` (dashboard), `/ride/` (PWA), `/api/*` (admin Basic Auth), `/mcp` (admin Basic
Auth), `/healthz` (no application data). Internal services use automatically supplied
service Basic Auth. The Java OpenAPI document is available through `/api/openapi`.
Browser mutations require `X-Unter-Request: 1` to prevent cross-origin form attacks.

## Checks

Run `npm ci --prefix frontend`, `npm --prefix frontend run build`, and
`npm --prefix frontend test` for frontend lifecycle tests. Worker isolation checks run
with `node --test .github/scripts/*.test.cjs` after the build.


```sh
uv run --project services/python pytest services/python/tests -q
AGENT_MODE=fake docker compose up -d --build
uv run --project services/python python scripts/integration.py
make migrations-check   # fresh, legacy and incremental Alembic upgrades
make readonly-check     # the MCP server's READER login can't write to core
make stats-check        # /stats endpoints and MCP tools count a known scenario
make discount-check     # rider discounts: job, budget, pricing, stats, MCP tools and grant pushes
make rider-report-check # the agent's rider report, per-kind schedules (fake mode)
uv run --project services/python python scripts/scan-secrets.py
```

CI runs all of these. The unit tests include `test_deploy_manifests.py`, which fails when the
Kubernetes manifests drift from `scripts/generate-manifests.py`, reference a Secret key that
`sync-secrets.py` doesn't copy, or lack a network-policy path a pod is configured for.

The integration check exercises auth/CSRF, seeded data, remote MCP discovery and
reads, schedule and report settings, proposal events, worker delivery, a report run, its
stored report, `report.ready` delivery, the mailer's delivery record, report decisions and
the cooldown. It creates a rejected test proposal, a run and a report. Run it against a
fresh local stack with scheduling disabled. It never prints credentials or model
responses. To test real inference, start the stack with `AGENT_MODE=live` instead.

For deterministic map providers during integration checks:

```sh
COMPOSE_FILE=compose.yaml:compose.test.yaml AGENT_MODE=fake docker compose up -d --build
COMPOSE_FILE=compose.yaml:compose.test.yaml make ride-check
BROWSER=chromium-browser uv run --project services/python python scripts/ride-browser-check.py
BROWSER=chromium-browser uv run --project services/python python scripts/dashboard-browser-check.py
```

These checks create profiles, trips, reports and rules. Use an isolated stack with scheduling
disabled and other drivers offline. `compose.test.yaml` is test-only and is never deployed.
The dashboard browser check opens the rider pages (overview, rider reports, both schedules) and saves
a discount policy through its confirmation, then restores the values it changed. The ride browser check exercises address selection, estimated fare, road guidance, the full ride lifecycle,
earnings/history, mobile layout, reload recovery and service-worker cache isolation. It also gives
its passenger a discount (written straight into core) and checks the banner, the discounted estimate and
price, and that the driver earns the full fare.

## Concurrent market simulation

`make simulate` runs parallel rider and driver clients through the real gateway, with
random traffic, rotating demand hotspots and deliberate booking/offer transition races.
It retains trips and events for analytics and writes timestamped timings, checks and
stats snapshots under `.local/simulations/`. Use an isolated local or staging stack;
startup refuses existing active traffic. See [client simulator](docs/client-simulator.md)
for soak runs, configuration, cleanup and evidence. CI runs a short simulation and saves
its evidence as an artifact.

## Deployment

See [deploy/README.md](deploy/README.md). Successful pushes to `main` run checks,
build SHA-tagged GHCR images, publish a full manifest snapshot on the generated
`deployments` branch, and let Flux reconcile. Never merge that generated branch
back into `main`. CI does not receive the OpenAI key or production credentials.

## Database migration history

All three databases have versioned schema tracking: Flyway for `core`, and separate
Alembic histories for `agent` and `activity`. Services automatically apply pending
migrations on startup, including fresh local installations. The initial Python
revisions safely adopt compatible existing tables without losing their records.

See [database migrations](docs/database-migrations.md) for current-version commands,
adding migrations, using another local database, migration tests and dump/restore.

### Clerk sign-in and Stripe Checkout

Set `CLERK_PUBLISHABLE_KEY` to the publishable key from your Clerk development
instance. For Docker Compose, use the root `.env`. The gateway verifies session
signatures against Clerk's JWKS and accepts only origins in
`CLERK_ALLOWED_ORIGINS` (space-separated). It exposes the publishable key to
the browser at runtime.

1. Open `http://localhost:5180/ride/passenger` and sign up with Clerk.
2. In your Clerk instance, open **Sessions → Customize session token** and add
   `{"email": "{{user.primary_email_address}}"}`. Clerk only makes verified
   addresses primary. Put your own email in `CLERK_ADMIN_EMAILS` (space-separated;
   `CLERK_DRIVER_EMAILS` works the same) and recreate the gateway
   (`docker compose up -d --force-recreate gateway`). Everyone else asks for
   driver or administrator access from the ride app's menu, or from the driver
   screen, and an administrator approves them under **Access requests** in the
   dashboard. Approval takes effect on their next page load. Passengers can create
   a profile as soon as they sign in. The dashboard is at `/` and the driver
   app is at `/ride/driver`. Ride profiles created with Clerk follow the
   account across devices. Existing demo profiles remain separate.
3. Put the sandbox API key in `STRIPE_SECRET_KEY` in the same `.env`.
   Log the Stripe CLI into that sandbox and run:

   ```sh
   stripe listen --events checkout.session.completed,checkout.session.expired --forward-to http://localhost:5180/api/stripe/webhook
   ```

   Add the signing secret shown by the listener as `STRIPE_WEBHOOK_SECRET`
   and recreate the gateway. Keep the listener running. Use the same origin
   in `UNTER_PUBLIC_ORIGIN` for the Checkout return URL. For a public deployment,
   register an HTTPS snapshot webhook for those events at `/api/stripe/webhook`
   and configure the deployed endpoint's signing secret.
4. Complete a trip and use **Pay with Stripe** in the passenger app with a
   [Stripe test card](https://docs.stripe.com/testing#cards). A signed Stripe
   event marks the trip paid. The driver sees the fare after the 10% Unter
   commission, with bonuses tracked separately. Unter collects the payment.
   The earnings ledger records amounts for later settlement.

Keep secrets in local `.env` or the deployment's secret store. The existing
Basic Auth configuration remains available for local demos when Clerk is unset
and for the machine-facing MCP endpoint.
