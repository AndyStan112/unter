# Rider discounts and client reports: implementation plan

Status: **all steps done (2026-12-05)**; not yet released. Plan date: 2026-12-05. Open questions are in section 14 and known
risks in section 15.

This plan covers **automatic rider discounts** and a **client report** about them. There are two
kinds of discount:

- **win-back:** for riders who used to ride and haven't for a while
- **loyalty:** for riders who spent a lot last month

Discounts are percentages of the fare, with a cap in RON per trip, a limit per rider and a monthly
budget. Unlike surge rules and incentives, **no person approves individual discounts.** People set the
policy, and `core` applies it. The agent only reports on what happened.

It builds on [surge-incentive-agent-plan.md](surge-incentive-agent-plan.md) (the surge plan) and reuses
its pieces:

- the read-only `READER` login
- the stats endpoints in `core`
- the MCP tools
- the agent's report pipeline, outbox, mailer and Reports view

[core-api-contract.md](core-api-contract.md) and [db-schema.md](db-schema.md) describe the
current state. Driver reports will follow in a separate plan.

---

## 1. Decisions

| Topic | Decision | Source |
|---|---|---|
| Who applies discounts | `core` runs the discount rules itself, as a deterministic job. The agent only reports. | decided 2026-12-05 (option A) |
| Who pays | The platform. Drivers are paid the fare **before** the discount. | decided 2026-12-05 |
| What counts as usage | Completed trips only, tracked by `riders.last_completed_at` and `riders.completed_trips` | decided 2026-12-05 |
| Win-back | Last completed trip 30 to 90 days ago, at least 3 completed trips in total. 15 %, at most 10 RON per trip, 2 trips, valid for 14 days. | decided 2026-12-05 |
| Loyalty | The previous **calendar month's** spend, counted before discounts. Tier 1 ≥ 150 RON gets 5 %, at most **3 RON** per trip. Tier 2 ≥ 300 RON gets 10 %, at most 10 RON per trip. 10 trips in the month. | decided 2026-12-05 (calendar month, Tier 1 cap). Thresholds and percentages suggested, not yet confirmed |
| Monthly budget | **5000 RON** | decided 2026-12-05 |
| Months | Calendar months in `Europe/Bucharest`, as `Earnings` already uses for "today" | suggested |
| One discount per trip | If a rider has more than one active discount, the trip uses the larger one | suggested |
| With surge | The discount is applied after surge. The same RON cap applies. | suggested |
| Who can get discounts | Riders with an account, once rider sign-in exists (section 6.3). A rider riding with themselves as the driver doesn't count. | suggested |
| Win-back cooldown | At most one win-back discount per rider every 90 days | decided 2026-12-05 |
| Budget split | None: win-back and loyalty share one 5000 RON pool | decided 2026-12-05 |

### 1.1 What stays the same: the agent never writes to `core`

Section 1 of the surge plan still holds. Nothing in this plan gives the agent, the MCP server or the
mailer a way to write to `core`:

- **Discounts are created by `core`**, from a policy that admins edit through the gateway with the
  `SERVICE` login, the same way they edit everything else.
- **The new MCP tools are read-only.** They call new `GET` endpoints with the `READER` login, and each
  one is added to `READ_ONLY_TOOLS` in `tests/test_mcp_read_only.py`.
- **The report recommends nothing that anyone acts on automatically.** Its warnings are for people to
  read, and changing the policy is a manual edit in the dashboard.

Every change in this plan that touches `core` happens in a service Andy owns, so the core parts of
steps 1 to 4 need his agreement, as before.

---

## 2. Architecture

```mermaid
flowchart LR
    subgraph core_svc[core service, Java]
        POL[(discount_policy)]
        JOB[Discounts job<br/>every 10 min]
        GR[(rider_discounts)]
        PR[Pricing at assignment]
        ST[GET /stats/riders<br/>GET /stats/discounts]
        OUT[outbox]
        POL --> JOB --> GR
        GR --> PR
        JOB -- rider.discount_granted --> OUT
    end

    ADMIN[dashboard admin] -- PUT /discount-policy<br/>via gateway --> POL
    RIDER[rider app] -- ride-plan, trips,<br/>GET /riders/id/discounts --> PR

    MQ{{RabbitMQ}}
    OUT --> MQ
    MQ -- rider.discount_granted --> WORKER[worker: push to rider]

    subgraph analytics[our part]
        MCP[MCP server<br/>read-only tools]
        AG[agent<br/>riders report]
        MAIL[mailer]
    end
    MCP -- GET only, READER --> ST
    AG --> MCP
    AG -- report.ready kind=riders --> MQ --> MAIL
```

**How a discount reaches a rider:**

1. The `Discounts` job in `core` finds riders who qualify under the current policy. It creates a grant
   in `rider_discounts`, as long as the budget allows, and writes `rider.discount_granted` to the
   outbox in the same transaction.
2. The worker turns that event into a push notification to the rider.
3. The rider sees the discount in the app and in the fare estimate.
4. When a driver accepts the rider's trip, `core` fixes the price with the discount already taken off,
   and records which grant was used.
5. When the trip completes, the driver is paid the fare before the discount, and the trip's
   `discount_amount` is what the platform paid.

**How a client report is made** (the same shape as a zone report):

1. The agent's scheduler fires for the `riders` report.
2. The agent reads `rider_snapshot` through MCP.
3. Fixed checks in plain Python raise warnings.
4. The LLM writes only the summary.
5. The report and its `report.ready` event are stored in one transaction.
6. The mailer sends it, and the Reports view shows it.

---

## 3. Data model in `core` (migrations `V11__rider_usage.sql` and `V12__rider_discounts.sql`)

`V11` (step 1) adds the usage columns and the trip fare columns (3.1, and 3.4 without `discount_id`).
`V12` (step 2) adds the policy, grants and run log (3.2, 3.3, 3.5) and then `trips.discount_id`, which
needs `rider_discounts` to exist.

### 3.1 `riders`: usage columns

```sql
ALTER TABLE riders
  ADD COLUMN last_completed_at timestamptz,
  ADD COLUMN completed_trips integer NOT NULL DEFAULT 0 CHECK (completed_trips >= 0);
CREATE INDEX riders_last_completed ON riders (last_completed_at) WHERE last_completed_at IS NOT NULL;

-- Backfill from existing trips.
UPDATE riders r SET last_completed_at = t.last, completed_trips = t.n
FROM (SELECT rider_id, max(completed_at) AS last, count(*) AS n
      FROM trips WHERE status = 'COMPLETED' GROUP BY rider_id) t
WHERE t.rider_id = r.id;
```

`Trips.complete` updates both columns in the transaction that completes the trip, right next to
`earnings.settle`. The `trips` table remains the source of truth, and these two columns are a summary
the discount job can query cheaply.

The update only runs when the status actually changes to `COMPLETED`. A repeated completion returns
early, as it does now, so the counter can't count a trip twice.

### 3.2 `discount_policy`: versioned, insert-only

Each change inserts a new row. The newest row is the policy in force. Every grant records the policy
version that created it, so a report can always explain a grant, even after the policy changes.

```text
discount_policy
    id                      bigint identity PK      -- the version
    enabled                 boolean   default true
    monthly_budget_ron      numeric(10,2) 5000.00
    winback_inactive_days   int    30
    winback_max_days        int    90
    winback_min_trips       int    3
    winback_percent         numeric(4,2) 15.00
    winback_max_ron         numeric(6,2) 10.00     -- per trip
    winback_trips           int    2
    winback_valid_days      int    14
    winback_cooldown_days   int    90
    tier1_spend_ron         numeric(10,2) 150.00
    tier1_percent           numeric(4,2)  5.00
    tier1_max_ron           numeric(6,2)  3.00     -- per trip (lowered 2026-12-05, Q2)
    tier2_spend_ron         numeric(10,2) 300.00
    tier2_percent           numeric(4,2) 10.00
    tier2_max_ron           numeric(6,2) 10.00     -- per trip
    loyalty_trips           int    10
    created_at              timestamptz
```

The migration inserts the defaults above as version 1.

CHECK constraints (enforced in `core`, whatever the dashboard sends):

- percentages are above 0 and at most 50
- caps are above 0
- `winback_max_days > winback_inactive_days`
- `tier2_spend_ron > tier1_spend_ron`
- every count is at least 1

### 3.3 `rider_discounts`: the grants

```text
rider_discounts
    id              uuid PK
    rider_id        uuid FK riders
    kind            text CHECK (kind IN ('winback','loyalty'))
    tier            smallint NULL CHECK (tier IN (1,2))          -- loyalty only
    percent         numeric(4,2)
    max_discount    numeric(6,2)                                 -- RON per trip
    max_trips       int
    starts_at, ends_at timestamptz CHECK (ends_at > starts_at)
    budget_month    date          -- first day of the Bucharest month whose budget it counts against
    period          date NULL     -- loyalty: the month it is valid for
    policy_id       bigint FK discount_policy
    basis           jsonb         -- why it was granted: {"last_completed_at","completed_trips"} or {"month","spend"}
    created_at      timestamptz
UNIQUE (rider_id, period) WHERE kind = 'loyalty'     -- one loyalty grant per rider per month
INDEX (rider_id, ends_at)
INDEX (budget_month)
```

**A grant has no "trips used" counter.** Its uses are the trips that point to it and haven't been
cancelled or left unmatched. So:

- a trip cancelled after a driver accepted it gives the use back automatically
- the number can't drift out of step with the trips

A rider can only have one open trip at a time (`one_open_trip_per_rider`), so two trips can't use
the last remaining use at the same moment.

### 3.4 `trips`: what the rider paid and what the driver earned

```sql
-- V11
ALTER TABLE trips
  ADD COLUMN fare_before_discount numeric(10,2),
  ADD COLUMN discount_amount numeric(10,2) NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
  ADD CONSTRAINT trips_discounted_price CHECK (
    fare_before_discount IS NULL OR (price IS NOT NULL AND price = fare_before_discount - discount_amount));
CREATE INDEX trips_completed_month ON trips (completed_at) WHERE status = 'COMPLETED';

-- V12
ALTER TABLE trips
  ADD COLUMN discount_id uuid REFERENCES rider_discounts(id),
  ADD CONSTRAINT trips_discount_consistent CHECK ((discount_id IS NULL) = (discount_amount = 0));
CREATE INDEX trips_discount ON trips (discount_id) WHERE discount_id IS NOT NULL;
```

- `price` keeps its current meaning: **what the rider pays.**
- `fare_before_discount` is set on every trip assigned from now on, and is null on older trips.
- `Earnings.settle` pays the driver `coalesce(fare_before_discount, price)`. `driver_earnings`
  doesn't change: `fare` is still what the driver earns.

### 3.5 `discount_runs`: a log of each job run

```text
discount_runs
    id uuid PK, ran_at timestamptz, policy_id bigint,
    kind text, qualified int, granted int, blocked_by_budget int, skipped_active int, skipped_cooldown int
```

This is the only place that records riders who qualified but got nothing. The report needs that to
say when the budget, rather than the thresholds, is what limits discounts. Rows older than 180 days
are deleted by the job.

---

## 4. The `Discounts` job in `core`

It's a `@Scheduled` component, like the `Dispatch` sweep, running every 10 minutes.

- **One instance at a time:** each run is one transaction under `pg_advisory_xact_lock`, so with
  several `core` instances only one creates grants at a time. That matters because of the budget
  check.
- **Safe to run often:**
  - the unique loyalty index stops duplicate loyalty grants
  - the active-grant check and the cooldown stop duplicate win-back grants
  - a run after downtime simply catches up
- **Disabled policy:** if `enabled = false`, the job does nothing and logs nothing.
- **Order within a run:** loyalty first, then win-back. When a grant doesn't fit the remaining budget,
  the job goes on to the next rider, so a smaller grant can still fit.
- **`POST /discounts/run`** (`SERVICE` only) runs the job immediately and returns the run's counts.
  Admins can use it, and it lets `discount-check.py` test the job deterministically.
- **Log counts** describe each run: `qualified = granted + blocked_by_budget + skipped_active +
  skipped_cooldown`. A rider who already holds this month's loyalty grant counts as `skipped_active`.

### 4.1 Win-back

A rider qualifies when **all** of these hold:

- `completed_trips >= winback_min_trips`
- `last_completed_at` is at least `winback_inactive_days` ago and at most `winback_max_days` ago
- they have no active grant of any kind with uses left (`skipped_active` in the log)
- they had no win-back grant in the last `winback_cooldown_days` (`skipped_cooldown`)

The grant: `winback_percent` off, at most `winback_max_ron` per trip, for `winback_trips` trips, from
now until now + `winback_valid_days`.

### 4.2 Loyalty

**Spend** for a month is the sum of `coalesce(fare_before_discount, price)` over the rider's completed
trips with `completed_at` in that Bucharest month. Trips where the rider is also the driver are left
out once accounts make that detectable (6.3).

- **Spend that qualifies:** at least `tier2_spend_ron` gives Tier 2, otherwise at least
  `tier1_spend_ron` gives Tier 1.
- **The grant:** that tier's percentage and cap (`tier1_max_ron` / `tier2_max_ron`), for `loyalty_trips`
  trips. It runs from the start of the month, or from now if granted later, until the start of next
  month. `period` is the current month.
- **When it's checked:** on every run during the month, for riders who qualify and have no grant for
  this month yet. So a rider blocked by the budget on the 1st can still get the discount later, if
  budget frees up. It still ends at the end of the month.
- **Order when budget is short:** Tier 2 before Tier 1, and higher spend first within a tier.

### 4.3 Budget: a grant must never promise money the budget doesn't have

Each grant counts against the budget of the month **it was granted in** (`budget_month`). A win-back
granted on 25 December and used on 3 January counts against December. This keeps the arithmetic
simple and means each month's limit is checked once, when the grant is made.

What a grant **reserves:**

- **active grant:** the discounts already used, plus remaining uses × `max_discount`, which is the
  most it could still cost
- **ended grant:** only the discounts actually used, so whatever wasn't used is released

A new grant is made only if the reserved total for this month plus the new grant's worst case is at
most `monthly_budget_ron`. Win-back and loyalty share this one pool. Otherwise the rider counts as
`blocked_by_budget`.

**This guarantees:**

- actual spend never exceeds the budget
- a rider who has been granted a discount always gets it

**The cost** is that the reservation is pessimistic: it reserves the cap on every remaining use.
With the Tier 1 cap lowered to 3 RON (Q2), the worst cases are:

- Tier 1: 30 RON
- Tier 2: 100 RON
- win-back: 20 RON

So 5000 RON covers 50 Tier 2 riders, or 166 Tier 1 riders, or a mix of the two. The report shows reserved and actually spent next to each other, so this can be tuned further.

### 4.4 Events

`rider.discount_granted` `{"discount": {…}}` contains the grant including `rider_id`. A summary event
`discount.policy_changed` `{"policy"}` is sent when an admin saves a new policy.

---

## 5. Applying a discount to a trip

### 5.1 When a driver accepts (`Dispatch.accept`)

After the surge is looked up and the fare calculated (`fare`):

1. Find the rider's best grant: active now (`starts_at <= now() < ends_at`), with uses left, and
   "Best" means the largest discount on this fare.
2. `discount = min(round_half_up(fare × percent / 100, 2), max_discount, fare)`.
3. Set `fare_before_discount = fare`, `discount_amount = discount`, `discount_id`, and
   `price = fare − discount`.

All of this happens in the existing accept transaction, so the price, the use of the grant and the
`trip.assigned` event are committed together. If the trip is cancelled or ends unmatched later, the
use is returned automatically (3.3).

### 5.2 Fare estimate (`POST /ride-plan`)

The request gains an optional `rider_id`. When it's given, the estimate adds `fare_before_discount`,
`discount_amount` and the discount's kind.

The estimate is a preview, not a promise. A grant that ends between the estimate and the driver
accepting won't apply, the same as a surge that starts in between.

### 5.3 What changes in the API

- **Trip JSON** gains `fare_before_discount`, `discount_amount` and `discount_id`.
- **`GET /riders/{id}/discounts`** returns the rider's active grants with `trips_left` and `ends_at`.
  Each kind also shows its rule, for example "Tier 2: 10 % off, up to 10 RON per ride".
- **`GET /discount-policy`** returns the current policy (also available to `READER`).
  **`PUT /discount-policy`** inserts a new version (`SERVICE` only, through the gateway's admin login
  and CSRF header).
- `core-api-contract.md` gets these additions and the two new events.

---

## 6. Rider app and notifications

### 6.1 Rider app (PassengerPage)

- A discount banner when the rider has an active grant: kind, percentage, trips left, end date.
- The fare estimate shows the full fare crossed out next to the discounted one.
- `TripCard` and `TripHistory` show the discount on discounted trips.
- The driver's `EarningsCard` doesn't change: it already shows `fare`, which is now the full fare.

### 6.2 Push notification

`push.py` `notification()` handles `rider.discount_granted` for the passenger: "You have 15 % off your
next 2 rides" or "Thanks for riding: 10 % off this month".

Trip notifications expire after 2 minutes. This one expires at the earlier of 24 hours or the grant's
`ends_at`. The worker already receives every event (`#`), so no new queue is needed.

**As built (step 8):**

- **Rider app:**
  - `RideProvider` reads `GET /riders/{id}/discounts` for the passenger profile when the profile or
    its trip status changes, and otherwise every 30 seconds. An unknown rider has no discounts.
  - `DiscountBanner` sits under "Where to?", one row per grant: "15% off your next 2 rides",
    "Welcome back · up to 10.00 RON a ride · until 19 Dec" ("Thanks for riding with us" for
    loyalty). With more than one grant it adds "Each ride uses the discount worth the most on its
    fare." The end date is the last day the grant can be used, in Bucharest: a loyalty grant ends at
    midnight on the 1st, so it reads "until 31 Dec", not "until 1 Jan".
  - The estimate asks `/ride-plan` with the rider's id (cached per rider) and shows the full fare
    crossed out over the discounted one, with "15% off · estimated". If core doesn't know the
    rider, it asks again without the id.
  - The passenger's `TripCard` shows the price paid and "Includes a 1.88 RON discount · full fare
    12.50 RON"; `TripHistory` shows "−1.88 RON discount".
  - **Driver views:** `TripCard` and `TripHistory` used to show `price`, which is now what the
    rider paid. They show `fare_before_discount` (falling back to `price` for older trips), so the
    driver sees what they earn. `EarningsCard` needed no change.
- **Push:** `push.discount_notification()`:
  - win-back: "You have 15% off your next 2 rides", "Welcome back. Up to 10.00 RON off a ride,
    until 19 Dec. Applied automatically."
  - loyalty: "Thanks for riding: 10% off this month", "Up to 10.00 RON off each of your next 10
    rides, until 31 Dec. Applied automatically."
  - It goes to the rider's passenger subscriptions only, opens `/ride/passenger`, and expires at
    the earlier of 24 hours or `ends_at`. A grant that has already ended sends nothing.
- **Tested:**
  - `frontend`: `DiscountBanner.test.tsx` (wording, last day, several grants), `ridePlanning.test.ts`
    (rider id sent and cached per rider, unknown rider falls back) and `RideProvider.test.tsx`
    (discounts read every 30 s and when the trip changes).
  - `tests/test_push.py`: both titles and bodies, the last day, the 24-hour and `ends_at` expiry, an
    ended grant, and that the event reaches only the rider.
  - `discount-check.py`: the grant events core published reach the worker, and each queues a push
    for its rider's passenger subscription only (not a driver subscription with the same id, not
    another rider), with the real payload. The subscriptions are added in a transaction that is
    rolled back, so nothing is sent.
  - `ride-browser-check.py` gives the browser's passenger a win-back grant and checks the banner,
    the crossed-out estimate (12.50 → 10.62 RON), the arrived card, the history, that the driver
    earns the full fare (plus any bonus), and "15% off your next ride" after one use. Screenshots
    in `.local/map-passenger-discount*.png`.

### 6.3 Rider accounts

Rider sign-in is planned. Until it exists, a rider is a UUID kept in browser storage. This plan
doesn't depend on it:

- **Until sign-in exists,** every rider can receive discounts.
- **Once it exists,** the sign-in work adds a `require_account` policy field, so riders without an
  account can't get discounts. It's left out until then, because there is nothing it could check.
  Whether riders without accounts can keep their history by linking it to a new account is part of
  the sign-in work, not this plan.
- **Self-rides:** once a person can have both a driver and a rider account, trips where both belong
  to the same person are left out of spend and get no discount. Until then the budget and per-rider
  limits cap that abuse (section 15).

---

## 7. Stats endpoints in `core` (read-only)

Same rules as `Stats.java`:

- read-only transactions
- totals only, never rows for individual riders
- `from`/`to` windows, here at most 93 days

**`GET /stats/riders`** describes the current state, at the time of the request:

| Field | Definition |
|---|---|
| `thresholds` | the boundaries used, from the current policy (`at_risk_days`, `inactive_days`, `max_days`, `min_trips`, the tier spends) |
| `riders` | a partition of all riders that adds up to `total`: `never_rode`, `active` (last trip under `at_risk_days` ago), `at_risk` (from `at_risk_days` to `inactive_days`: the last 30 % before win-back, so 21–30 days by default), `lapsed_winback_eligible` / `lapsed_too_few_trips` (30–90 days, split at the minimum trips), `gone` (over 90 days). Also `new_30d`: created in the last 30 days |
| `last_month`, `this_month` | riders who completed a trip in that Bucharest month: `rode`, `below_tier1` (of which `near_tier1`: within 20 % below Tier 1), `tier1` (of which `near_tier2`), `tier2`, `total_spend`, `median_spend`. Spend is counted as the job counts it. This month is "so far" |
| `tier_retention` | of last month's Tier 1/2 riders: `last_month_tiered`, `riding_this_month`, `requalified_so_far` (already spent enough this month for the same tier) |

**`GET /stats/discounts?from=&to=`** covers a window (default the last 7 days, at most 93):

| Field | Definition |
|---|---|
| `policy` | the current version `id`, and `changed_in_window` |
| `granted` | grants created in the window: `winback`, `loyalty_tier1`, `loyalty_tier2` |
| `latest_run` | the newest job run's counts per kind. Each run counts riders as they are at that moment, so runs are never summed (changed from "summed over the window" in the first draft) |
| `max_blocked_by_budget` | the most riders the budget blocked at once, over the runs in the window, per kind |
| `trips` | per kind, completed discounted trips in the window: `discounted_trips`, `fare_total`, `discount_total`, `avg_discount`, `discount_share` (discount ÷ fare), `cap_hits` / `cap_hit_rate` (the cap limited the discount) |
| `winback_outcome` | win-back grants that **ended** in the window: `ended`, `used`, `used_fully`, `unused`, `followed_up` (used and ended at least 30 days ago), `rode_again_30d` (of those, riders who completed another trip, not on that grant, within 30 days of its end) |
| `budget` | `this_month` and `last_month`, by grant month: `budget` (in force at the month's end), `reserved` (as the job counts it), `spent` (discounts on completed trips), `remaining`, and for this month `projected_spend` (spent so far scaled to the whole month; null in its first day). There is no `loyalty_reserved`: win-back and loyalty share one pool |

`scripts/discount-check.py` (`make discount-check`, in CI) checks these numbers against a known
scenario, as `stats-check.py` does for zones (section 12).

---

## 8. MCP tools

Added to `mcp_server.py`, read-only, and listed in `READ_ONLY_TOOLS`. The server instructions get one
sentence about rider tools. Rider tools allow windows of up to 93 days. `stats.MAX_WINDOW` stays at
7 days for zone tools.

| Tool | Arguments | Returns |
|---|---|---|
| `rider_cohorts` | – | `GET /stats/riders` |
| `discount_activity` | `start, end` | `GET /stats/discounts` without `budget` |
| `discount_budget` | – | budget for this month and last |
| `discount_policy` | – | the current policy |
| `rider_snapshot` | `start, end` (default: the last 7 days) | **one call combining all of the above**. The agent's main tool. |

As with zones, nothing goes back to the model at rider level: no ids, no names, no individual trips.

**As built (step 5):**

- **Windows:** `stats.window` takes a default and a longest window. `stats.rider_window` uses 7 and 93
  days and is checked before `core` is called, like the zone tools. The zone tools keep 24 hours and
  7 days.
- **`rider_snapshot`** returns `{window: {from, to, days}, riders, discounts, budget, policy}`:
  - `riders`: `GET /stats/riders`
  - `discounts`: `GET /stats/discounts` without `budget`, which moves to the top level
  - `policy`: the current policy

  That's three reads of `core`.
- **Rename:** the MCP server is now named "Unter analytics" (it was "Unter zone analytics"). Its
  instructions point to `rider_snapshot` for riders.

---

## 9. The client report in the agent

### 9.1 Report kinds (migration `agent_0006`)

The agent has one schedule and one settings row today (`id = 1`). This migration makes both per kind:

- **`schedule` and `report_settings`:** add `kind text` (`'zones'` for the existing row) and make it
  unique in place of `id = 1`. Add a `'riders'` row, disabled by default, with cron `0 8 * * 1`
  (Mondays 08:00), `Europe/Bucharest`, no recipients.
- **Window:** `report_settings` gets a `window_days` column (1–93, default 7) used by the rider
  report. The zone report keeps `window_hours`.
- **`reports` and `runs`:** add `kind text NOT NULL DEFAULT 'zones'`.
- **`check-migrations.py`:** must still find the existing schedule row unchanged. It's the same row,
  with `kind = 'zones'`.

Code changes:

- **Scheduler:** goes through each kind's row.
- **Runs:**
  - Both kinds share the advisory lock, so only one run happens at a time.
  - They also share `MAX_DAILY_RUNS` and the 30-second gap.
  - `POST /run` takes an optional `kind`.
- **Settings:** `GET`/`PUT /schedule` take `?kind=`, and leaving it out means `zones`, so the current
  dashboard keeps working.
- **Decisions:** `POST /decisions` already answers 404 for a proposal that doesn't exist, and a rider
  report has no proposals. That needs no change, but it should be covered by a test.

### 9.2 Pipeline (`unter/rider_report.py`, chosen in `report.build` by kind)

1. Read `rider_snapshot` through MCP for the last `window_days`.
2. **Checks** in `unter/analytics/rider_checks.py` (deterministic, thresholds in one config object):

   | Warning | Fires when |
   |---|---|
   | `budget_pace` | reserved ≥ 80 % of the budget, or projected spend ≥ 100 % |
   | `budget_blocking` | `blocked_by_budget > 0` in the latest run |
   | `loose_thresholds` | more than 40 % of riders active last month reached a tier |
   | `winback_unused` | at least 20 win-back grants ended in the window and fewer than 10 % were used |
   | `cap_binding` | more than 50 % of discounted trips hit the cap (riders get less than the stated percentage) |
   | `reservation_slack` | spent < 25 % of reserved for last month (the budget reservation is too pessimistic, Q2) |
   | `policy_off` | the policy is disabled while riders qualify |

   Each warning carries the numbers that triggered it. Warnings don't change anything; they're for
   the team to read.
3. **The LLM writes only the summary** (at most 2000 characters). It gets the numbers, the warnings
   and the policy:
   - It uses the same `CappedModel` as the zone report, with one structured call and no tools.
   - The instructions tell it to use only the numbers it was given and to suggest no new values.
   - It may describe what a warning means, but the dashboard is where the policy changes.
   - In fake mode, or if the model fails, the summary comes from a template, as it does for zones.
4. Store the report and the `report.ready` event (with `kind: "riders"`) in one transaction, as
   `store_report` already does.

**Report JSON:**

```json
{"kind": "riders", "generated_at": "…", "window": {"from": "…", "to": "…", "days": 7},
 "summary": "…", "cohorts": {…}, "discounts": {…}, "budget": {…}, "policy": {…},
 "warnings": [{"id": "budget_pace", "metrics": {…}}],
 "explained_by": "model|template", "model": "…", "note": null}
```

**As built (step 6):**

- **Migration `agent_0006`:**
  - `schedule` and `report_settings` get `kind`, unique. The CHECK `id = 1` becomes "id 1 is
    `zones`, id 2 is `riders`".
  - The migration adds the `riders` settings row. As for id 1, the agent adds the riders schedule row
    at start-up (disabled, `0 8 * * 1`, `Europe/Bucharest`), because `next_at` comes from the cron.
  - `runs.kind` and `reports.kind` are CHECKed to the two kinds, and `reports` has a
    `(kind, created_at)` index.
  - A downgrade removes rider reports with their deliveries and decisions. Rider runs stay in the
    history.
- **Scheduler:** both kinds' slots can come due in the same minute, for example on Monday at 08:00.
  So a scheduled run takes its slot (moves `next_at` on) only once it can start: the lock is free,
  no run is in progress and the 30-second gap has passed. Until then the slot stays due and is
  tried again every 5 seconds. A slot over the daily limit is used up and skipped, as before. This
  changes one thing for the zone report: a slot that finds a manual run in progress now runs right
  after it instead of being skipped.
- **Endpoints:**
  - `GET`/`PUT /schedule?kind=`: `window_days` (1–93) is the rider report's window, and
    `window_hours` stays the zone report's.
  - `POST /run?kind=`.
  - `GET /reports?kind=`: without `kind` it lists zone reports only, so the current dashboard never
    gets a rider report before step 7.
  - `GET /runs` lists both kinds, and each run has its `kind`.
  - An unknown kind is a 422.
- **Events:** `report.ready` always carries `kind`. Zone reports don't have it in their own JSON.
- **Mailer:** until step 7 it records rider reports as `skipped` ("no email layout for this report
  kind yet").
- **Checks (`rider_checks.py`):**
  - The limits are in `Limits`.
  - `loose_thresholds` needs at least 20 riders last month, and `cap_binding` at least 20 discounted
    trips of a kind. `cap_binding` can fire once per kind.
  - `reservation_slack` compares this month's projected spend with what this month reserves.
    Ended grants keep only what they used, so last month's reserved and spent are nearly equal.
  - `policy_off` fires when the policy is disabled and there are riders eligible for win-back or
    Tier 1/2 riders from last month.
- **Summary:** the model gets the totals, the policy and the warnings, and its summary is kept if it
  isn't blank and is at most 2000 characters. The template states the rider groups, last month's
  tiers, the grants and discount cost in the window, the budget and the warnings.
- **Tested:**
  - `tests/test_rider_checks.py`: each warning on both sides of its limit, the metrics, the order.
  - `tests/test_rider_report.py`: fake mode, model text kept, fallback for blank, too long and
    failing answers, and the real Agno call against a fake endpoint.
  - `tests/test_agent_kinds.py`: endpoints by kind, unknown kinds, each kind's builder and window,
    the stored kind and event, and no decisions on a rider report.
  - `tests/test_mailer.py`: rider reports are skipped.
  - `check-migrations.py`: both settings rows after fresh and legacy upgrades, existing rows
    unchanged, and `agent_0006` down and up again with a rider report in place.
  - `scripts/rider-report-check.py` (`make rider-report-check`, in CI), on a fake-mode stack:
    - the riders row's defaults, and bad kinds and windows
    - a manual rider run whose numbers match `core`, with the warnings recomputed
    - `report.ready` with `kind: "riders"`, the mailer's skip, and no decisions
    - a zone slot and a rider slot due in the same minute both run

### 9.3 Mailer and dashboard

- **Mailer (`report_email.py`):**
  - Chooses the layout by `kind`. Reports without `kind` are zone reports.
  - The rider email contains: summary, warnings, rider groups, discount activity, budget, and the
    policy version.
  - Subject: "Unter rider report: N warning(s)".
- **Dashboard:**
  - **Reports:** a filter by kind. A rider report is shown without approve or reject buttons.
  - **Overview:** the latest report of each kind.
  - **Schedule & runs:** one block per kind.
  - **New Discounts page:** the policy form (`PUT /api/discount-policy`, with a confirmation
    showing old and new values), plus this month's budget: budget, reserved, spent, remaining.

**As built (step 7):**

- **Email:** the rider layout is in `rider_email.py`, and `report_email.build_message` picks it by
  `kind`.
  - Subject: "Unter rider report, 05 Dec 2026 08:00 UTC: 2 warning(s)" (or "no warnings"), plus
    "[manual run]", in the same form as the zone subject.
  - Warnings show their numbers in plain words: shares as percentages, money in RON.
  - The email ends by saying there is nothing to approve and that the policy changes on the
    Discounts page.
  - The mailer no longer skips rider reports.
- **Dashboard:**
  - **Reports:** Zones and Riders tabs, kept in the URL (`/reports?kind=riders`). The rider card
    shows the summary, the warnings, key figures and the policy version. The tables (spend by
    month, discounted trips, win-back outcome, budget) are folded away. It has no approve or reject
    buttons.
  - **Overview:** a rider warnings tile, the latest rider report's summary and warnings, and this
    month's discount budget.
  - **Schedule & runs:** one block per kind, each with its run button, cron, window (hours for
    zones, days for riders) and recipients. The run history shows each run's kind.
  - **Discounts (`/discounts`):**
    - This month's budget, with the share reserved.
    - The policy form in three groups: budget, win-back, loyalty.
    - The browser checks the same limits as core, including the two that depend on other fields
      (win-back max days, Tier 2 above Tier 1), so mistakes are named before saving. Core stays the
      authority, and its message is shown if it refuses.
    - The confirmation lists each changed field, old → new.
  - The dashboard reads the policy (`/api/discount-policy`) and the budget (`/api/stats/discounts`)
    through the gateway, which calls core with the service login. Neither call goes through the
    agent.
- **Tested:**
  - `tests/test_mailer.py`: the rider layout (escaped, warnings, tables, policy, no approval text)
    and rider reports sent.
  - `frontend/src/services/discounts.test.ts`: every policy limit, the change list, warning text.
  - `frontend/src/components/riders/RiderReportCard.test.tsx`: summary, warnings, figures, and no
    approve or reject buttons.
  - `tests/test_frontend.py`: `/discounts` is served.
  - `rider-report-check.py` now checks:
    - the rider report's email delivery
    - the `/discounts` route
    - a policy refused by core with the field named, and a saved version
  - `scripts/dashboard-browser-check.py` (needs a browser, not in CI, like `ride-browser-check.py`):
    - the overview, rider reports with no approve or reject buttons, and both schedules
    - on the Discounts page, a limit named before saving, the confirmation's old → new values, and
      the saved version
    - screenshots in `.local/`

---

## 10. Privacy

- The model sees only totals and the policy. Riders appear in the report only as counts.
- Rider-level data stays in `core`: grants, trips, `riders` columns.
- `rider.discount_granted` carries `rider_id`, like every trip event already does. Only the worker
  uses it, to address the push notification.

---

## 11. Deployment

| File | Change |
|---|---|
| `V11__rider_usage.sql`, `V12__rider_discounts.sql` | section 3 |
| `core` | `Discounts` job, `Pricing`/`Dispatch.accept`, `RidePlanning`, `Earnings.settle`, `Trips.complete`, new endpoints. No new configuration: everything comes from `discount_policy`. |
| `agent_0006` | section 9.1 |
| `docs/core-api-contract.md`, `docs/db-schema.md` | new fields, endpoints and events |
| Manifests, network policy | **no change**: no new service or connection. The worker already receives every event, and the MCP server already reaches `core`. |
| `deploy/README.md` | upgrade order: deploy `core` (`V11`/`V12` and the backfill) before the agent's rider report is enabled |

**As built (step 9):**

- **`deploy/README.md`** has an "Upgrading to the rider discounts release" section:
  - nothing to prepare (no Secret keys, services, queues, network paths or quota)
  - discounts start on their own about 30 seconds after core starts, and how to stop them
  - release, verification and settings steps
  - rollback steps
- **Rollback catches:**
  - A discounted trip completed by the previous core pays the driver the discounted price.
  - The previous core doesn't keep rider usage up to date, so `V11`'s backfill must be re-run
    before rolling forward again.
  - The agent must be downgraded to `agent_0005` with the new image before its image is rolled
    back.
- **`docs/db-schema.md`** describes `V11`/`V12`. The API contract, the migration notes and the
  README were updated in steps 1–8.
- **Manifests and CI:** no manifest change. CI already runs `discount-check` and
  `rider-report-check`.

---

## 12. Tests

**`core`, `scripts/discount-check.py` (`make discount-check`, in CI).** The API can't create old
trips, so this check runs inside the test stack and prepares its data with SQL: it sets
`riders.last_completed_at`/`completed_trips` and inserts completed trips with past `completed_at`.
Then it runs the job and checks:

- **Win-back:**
  - boundaries: 29/30/90/91 days, and 2/3 trips
  - cooldown
  - no win-back while another grant is active
- **Loyalty:**
  - boundaries at 149.99/150/299.99/300 RON
  - spend counted before discounts
  - spend counted in Bucharest months, including a trip completed just after midnight on the 1st
  - only one grant per month, even when the job runs twice
- **Pricing:**
  - percentage vs cap
  - the larger of two grants is used
  - surge is applied before the discount
  - `price = fare_before_discount − discount_amount`
- **Uses:** a cancelled trip gives its use back, and a grant with no uses left isn't applied.
- **Driver pay:** the driver is paid the full fare, and the platform cost equals `discount_amount`.
- **Budget:**
  - never exceeded, including with two job runs started at the same time
  - one pool shared by win-back and loyalty
  - riders blocked by the budget are counted
  - a rider blocked earlier gets the grant once budget is released
- **Stats endpoints:** match the scenario.

**Python:**

- `tests/test_rider_checks.py`: table-driven, one case per warning and boundary
- `tests/test_rider_report.py`: fake mode, model text accepted or replaced by the template
- `tests/test_mcp_tools.py`: the new tools against a fake `core`, and window limits
- `tests/test_mcp_read_only.py`: allowlist updated
- `tests/test_mailer.py`: rider layout, and a report without `kind` still rendered as zones
- `tests/test_gateway_decisions.py`: a rider report has no proposals to decide
- `make migrations-check`: `agent_0006` keeps the existing schedule and settings rows

**Simulator (optional):** a `--history` option that backdates some riders' activity, so a demo stack
has riders in every group.

---

## 13. Work breakdown and order

1. ✅ **Usage columns and driver pay** (`V11`, done 2026-12-05): the `riders` columns and backfill,
   the new `trips` columns, and `Earnings.settle` on the full fare. Behaviour doesn't change yet.
   - `Dispatch.accept` sets `fare_before_discount = price`, and `discount_amount` stays 0.
   - `Trips.complete` updates the rider's usage from the trip row, only on the change to `COMPLETED`.
   - Rider JSON gains `completed_trips` and `last_completed_at`. Trip JSON gains
     `fare_before_discount` and `discount_amount`. Both are in `core-api-contract.md`.
   - Tested:
     - `check-migrations.py`: backfill on a populated pre-earnings database, including a rider with
       no trips.
     - `ride-check.py`: eight concurrent completions count once, a cancelled trip doesn't count, and
       the driver's earnings equal `fare_before_discount`.
     - All stack checks and the simulator pass on a fake-agent stack, and rider usage matched
       `trips` for every rider afterwards.
2. ✅ **Policy, grants and job** (`V12`, done 2026-12-05): `discount_policy`, `rider_discounts`,
   `discount_runs`, the `Discounts` job with the budget, the events, `GET/PUT /discount-policy`,
   `POST /discounts/run`.
   - **Uses view:** `V12` also adds the view `rider_discount_uses`, which lists each grant with its
     `uses` and `used`. The budget and active-grant checks read it, and steps 3–4 will too.
   - **Validation:** `PUT /discount-policy` checks every field in Java and returns a 400 that names
     the field. The same limits are CHECK constraints in the database.
   - **Schedule:** the job runs every 10 minutes after a 30-second start delay. Both values can be
     changed with `unter.discount-interval-seconds` / `unter.discount-initial-delay-seconds`.
   - **Tested:**
     - `scripts/discount-check.py` (`make discount-check`, in CI) prepares rider history with SQL,
       runs the job through `POST /discounts/run`, and checks:
       - the win-back boundaries (30 and 90 days, 3 trips), the cooldown and the active-grant rule
       - the loyalty tiers at 150 and 300 RON, counted on spend before discounts, at the Bucharest
         month edges, with cancelled trips ignored
       - repeated and concurrent runs, with one event per grant and the right tier in each event
       - the budget with 4 concurrent runs: never exceeded, smaller grants still fit, a blocked rider
         is granted later
       - a disabled policy
     - `readonly-check` now also covers the two new write endpoints.
     - The events reach the worker through RabbitMQ.
3. ✅ **Pricing** (done 2026-12-05): `Dispatch.accept`, `/ride-plan`, `GET /riders/{id}/discounts`,
   the trip JSON fields.
   - **One place picks the discount:** `Pricing.bestDiscount` chooses it, and both acceptance and the
     estimate use it. The best discount is the largest one on this fare; on a tie, the one ending
     first.
   - **The driver's offer** (`estimated_price`) stays the fare before discount, which is what the
     driver earns.
   - **`/ride-plan`** takes an optional `rider_id` and returns `400 unknown_rider` for an unknown
     rider. Without it, nothing changes for current clients.
   - **`GET /riders/{id}/discounts`** returns the terms and `trips_left`, but no ready-made text. The
     rider app (step 8) writes the label, so `core` holds no user-facing text.
   - **Tested:** `discount-check.py` books real rides through the API and checks:
     - the estimate with and without a rider, and an unknown rider
     - the price fixed on acceptance (12.50 RON fare, 15 % = 1.88 RON off, rider pays 10.62)
     - the driver paid 12.50
     - a ride cancelled after acceptance gives its use back
     - no discount after the last use
     - the larger of two discounts is chosen
     - the per-trip cap
4. ✅ **Stats endpoints** (done 2026-12-05): `GET /stats/riders` and `GET /stats/discounts` in
   `RiderStats.java`, in read-only transactions, totals only (section 7 describes them as built).
   - **Shared code:** `Stats.window` now takes a default and a maximum, and `Discounts.month()` is
     shared with the job.
   - **Tested:** `discount-check.py` measures the change a known scenario makes, so other riders on
     the stack don't matter. It checks:
     - every rider group, spend band and near-tier count, and tier retention
     - the median, against an independent calculation in Python
     - grants, discounted trips and cap hits per kind
     - the win-back outcome and return rate, using old grants made with SQL
     - spend counted against each grant's own budget month, and that `reserved` matches the job's
     - bad windows, and that no rider id appears in either response
   - `readonly-check` confirms the `READER` login can read both endpoints.
5. ✅ **MCP tools** (section 8, done 2026-12-05).
   - **Tested:**
     - `tests/test_mcp_tools.py` covers the rider window, the combined snapshot, each tool, and
       windows over 93 days refused before `core` is called.
     - `tests/test_mcp_read_only.py` and `integration.py` list the 12 reviewed read-only tools.
     - `discount-check.py` runs all five rider tools inside the MCP container (`READER` login)
       against the real `core`, and compares them with the endpoints.
6. ✅ **Agent** (done 2026-12-05): `agent_0006`, per-kind schedule and settings, `rider_checks.py`,
   `rider_report.py`. Section 9.2 has the as-built notes and the tests.
7. ✅ **Mailer and dashboard** (done 2026-12-05), including the Discounts page. Section 9.3 has the
   as-built notes and the tests.
8. ✅ **Rider app and push** (done 2026-12-05). Section 6 has the as-built notes and the tests.
9. ✅ **Docs and deployment** (done 2026-12-05). Section 11 has the as-built notes.

Steps 1–3 are `core` work and can ship (and be tested in the rider app) before any reporting exists.
Steps 5–6 can start against a fake `core` as soon as the response shapes from step 4 are agreed.

---

## 14. Open questions

1. ~~**Budget split**~~: **answered 2026-12-05: one 5000 RON pool** for win-back and loyalty.
2. ~~**Budget reservation**~~: **answered 2026-12-05: keep the worst-case reservation and lower the
   Tier 1 cap to 3 RON.**
3. ~~**Win-back cooldown**~~: **answered 2026-12-05: 90 days.**
4. **Tier thresholds and percentages** (150/300 RON, 5 %/10 %): confirm.
5. **Telling riders how close they are**, for example "Spend 30 RON more this month for 10 % off
   next month". `GET /riders/{id}/discounts` could return it cheaply, but it's a product decision.
6. **Policy changes mid-month:** grants already made keep their terms and only new grants use the
   new policy. Is that acceptable for loyalty grants made on the 1st?

## 15. Known risks (accepted for now)

1. **No rider accounts yet.** Until sign-in exists, a rider is a browser profile. A person can't
   create discount eligibility by clearing storage, since a new rider has no history. But the per-rider
   limits are really per-browser limits.
2. **Self-rides** (the same person as driver and rider) can turn platform-paid discounts into cash
   until accounts link the two. The cost is capped by the per-rider and monthly limits.
3. **Estimate ≠ final price** if a grant ends or runs out between the estimate and the driver
   accepting (section 5.2).
4. **Win-back results show correlation, not effect.** Without a comparison group of eligible riders
   who get no discount, the report can't show whether the discount brought a rider back. A small
   random comparison group can be added later as a policy field.
