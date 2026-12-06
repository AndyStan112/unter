# `core` API and events

`core` owns all ride data: riders, drivers (including their live position), trips, offers, prices, surge rules, incentives and proposals. Other services read it through this API or follow it through RabbitMQ events. Nobody else touches its database.

## Basics

- **Base URL:** `https://unter.windogs.win/api/<path>` from outside (mobile app, browser), with a Clerk bearer session when configured. Inside the cluster it's `http://core:8080/<path>` with the service Basic Auth.
- **Mutations through the gateway** (POST/PATCH) need the header `X-Unter-Request: 1`.
- **Format:** JSON with `snake_case` keys, UUID ids, UTC ISO-8601 times (`2026-11-02T08:15:30Z`), coordinates as `{"lat": 45.7537, "lon": 21.2257}`, money in RON.
- **Errors:** `{"error": "<code>", "message": "<text>"}`.
    - `400`: invalid input (`invalid_request`, `unknown_zone`, `unknown_rider`).
    - `404`: unknown id (`not_found`).
    - `409`: the action doesn't fit the current state, or someone else got there first. A 409 is a normal outcome: show it and move on. Codes: `driver_busy`, `rider_has_open_trip`, `not_your_trip`, `not_your_offer`, `offer_expired`, `offer_not_pending`, `trip_not_cancellable`, `trip_not_assigned`, `trip_not_picked_up`, `proposal_not_pending`.
- **Errors from the gateway itself** (before the request reaches `core`) use `{"detail": "<text>"}` instead:
    - `401` wrong or missing login
    - `403` missing `X-Unter-Request`
    - `404` invalid path
    - `413` body over 16 KB
    - `503` `core` unreachable
- **No login:** the app creates its rider or driver once, keeps the returned `id`, and sends it in the request body where needed.
- **Mobile app:** a native app can call the API as is. A web app or PWA served from another address would be blocked by the browser: the gateway sends no CORS headers, so that would need a gateway change first.
- **Other services in the cluster:** only the gateway and the MCP server are allowed to call `core` directly (Kubernetes network policy). Anything else goes through the gateway, or asks Andy for a policy entry.
- **Full API docs (OpenAPI 3.1):** `https://unter.windogs.win/api/openapi`, as JSON behind the same login. Load it into any OpenAPI viewer to browse it. Its `servers` entry (`http://core:8080`) is the address inside the cluster: from outside, use the base URL above.

## How a ride works

1. The rider requests a trip. `core` looks for the **nearest AVAILABLE driver whose position was updated in the last 2 minutes** and offers them the trip.
2. The driver has **30 seconds** to accept. If they reject, don't answer, or go offline, the trip is offered to the next nearest driver. A driver is never offered the same trip twice.
3. If no driver takes the trip within **2 minutes**, it becomes `UNMATCHED`.
4. On accept, the price is fixed: **(5.00 RON + 2.50 RON per booked road km, with a labelled straight-line fallback when routing is unavailable) × the pickup zone's surge** (1.0 without surge), **minus the rider's best discount**: its percentage of that fare, rounded half up to 0.01 RON and at most its cap. The trip records `fare_before_discount`, `discount_amount` and `discount_id`. Unter takes a 10% commission on the final fare, rounded half up to 0.01 RON. The trip records `commission` and `driver_fare`; the incentive bonus is tracked separately. A cancelled or unmatched trip gives its use back.
5. At acceptance, core also snapshots the newest active pickup-zone incentive. The passenger fare excludes it.
6. The driver picks up, then completes the trip, and is `AVAILABLE` again. Completion atomically records
   the fare + locked bonus in `driver_earnings` with `payment_status=mock_settled`. Repeated completion
   by that driver returns the completed trip and does not credit it again. No real money moves.

A rider can have only one open trip at a time.

## Objects

```jsonc
// Zone: Centru, Iosefin, Fabric. A point belongs to the zone with the nearest center.
{"name": "Iosefin", "lat": 45.7480, "lon": 21.2080}

// Rider. completed_trips and last_completed_at are updated when one of the rider's trips completes.
{"id": "…", "name": "Ana", "created_at": "…", "completed_trips": 4, "last_completed_at": "…"}

// Driver. status: OFFLINE | AVAILABLE | OFFERED | ON_TRIP. position and zone are null until the first location update.
{"id": "…", "name": "Mihai", "status": "AVAILABLE", "current_trip_id": null,
 "position": {"lat": 45.7502, "lon": 21.2101}, "position_updated_at": "…", "zone": "Iosefin"}

// Trip. status: REQUESTED → OFFERED → ASSIGNED → PICKED_UP → COMPLETED,
//       or CANCELLED / UNMATCHED. OFFERED can go back to REQUESTED when an offer ends.
{"id": "…", "rider_id": "…", "driver_id": null, "zone": "Iosefin",
 "pickup": {"lat": …, "lon": …}, "dropoff": {"lat": …, "lon": …},
 "status": "REQUESTED", "surge_multiplier": null, "price": null,
 "requested_at": "…", "assigned_at": null, "picked_up_at": null,
 "completed_at": null, "cancelled_at": null}

// Offer: a trip proposed to one driver. status: PENDING | ACCEPTED | REJECTED | EXPIRED
{"id": "…", "trip_id": "…", "driver_id": "…", "status": "PENDING",
 "created_at": "…", "expires_at": "…", "responded_at": null}

// Proposal. type: surge | incentive | null. status: pending | approved | rejected
{"id": "…", "zone": "Iosefin", "type": "surge",
 "params": {"multiplier": 1.5, "starts_at": "…", "ends_at": "…"},
 "reason": "…", "status": "pending", "created_at": "…", "decided_at": null}

// Surge rule / incentive: what an approved proposal creates.
{"id": "…", "zone": "Iosefin", "multiplier": 1.5, "starts_at": "…", "ends_at": "…", "proposal_id": "…"}
{"id": "…", "zone": "Fabric", "bonus_per_trip": 5.00, "starts_at": "…", "ends_at": "…", "proposal_id": "…"}
```

## Endpoints

**Driver app**

| Call | Body | Returns |
|---|---|---|
| `POST /drivers` | `{"name"}` | `201` the new Driver (`OFFLINE`) |
| `POST /drivers/{id}/online` | | Driver. Already online or busy: no change |
| `POST /drivers/{id}/offline` | | Driver. A pending offer is handed back. `409 driver_busy` during a trip |
| `POST /drivers/{id}/location` | `{"lat", "lon"}` | `204`. Send every 5–10 s while online: without it the driver gets no offers |
| `GET /drivers/{id}/earnings` | | Recorded earnings, fares, bonuses, today (Bucharest), completed count and last 50 settlements |
| `GET /drivers/{id}/offer` | | `{"offer", "trip", "estimated_price"}`, or `204` if none. Poll every 2–3 s |
| `POST /offers/{id}/accept` | `{"driver_id"}` | `{"offer", "trip"}` (trip `ASSIGNED`, price fixed) |
| `POST /offers/{id}/reject` | `{"driver_id"}` | Offer |
| `POST /trips/{id}/pickup` · `/complete` | `{"driver_id"}` | Trip |

**Rider app**

| Call | Body | Returns |
|---|---|---|
| `POST /riders` | `{"name"}` | `201` the new Rider |
| `POST /ride-plan` | `{"pickup", "dropoff", "rider_id"?}` | Road geometry, distance, duration, steps, estimated fare, surge and mock payment mode; explicit fallback warning when unavailable. With `rider_id`: `fare` is after the rider's best discount, with `fare_before_discount`, `discount_amount` and `discount` (`{"id", "kind", "tier", "percent", "max_discount", "amount"}`, or null). A preview: the price is fixed on acceptance. `400 unknown_rider` |
| `GET /riders/{id}/discounts` | | The rider's usable discounts, ending soonest first: `[{"id", "kind", "tier", "percent", "max_discount", "max_trips", "trips_left", "starts_at", "ends_at"}]`. A ride uses only the largest one for its fare |
| `POST /trips` | `{"rider_id", "pickup", "dropoff", "pickup_label"?, "dropoff_label"?}` | `201` Trip: already `OFFERED` if a driver was free, otherwise `REQUESTED` |
| `GET /trips/{id}` | | Trip. Poll every 2–3 s to follow progress |
| `GET /drivers/{id}` | | Driver, including position, to show the driver approaching |
| `POST /trips/{id}/cancel` | `{"rider_id"}` | Trip. Allowed until pickup |

**Dashboard, MCP, agent**

| Call | Body | Returns |
|---|---|---|
| `GET /zones` | | list of Zone |
| `GET /drivers?status=` | | list of Driver (`status` optional) |
| `GET /trips?status=&zone=&limit=&riderId=&driverId=` | | list of Trip, newest first (`limit` 1–200, default 50) |
| `GET /surge` · `GET /incentives` | | what applies right now: at most one per zone, the newest active one |
| `GET /proposals` | | the 50 newest Proposals |
| `POST /proposals` | `{"zone", "reason", "type", "params"}` | Proposal (`pending`) |
| `POST /report-approvals` | `{"report_id", "proposal_id", "proposal": {"zone", "type", "params", "reason"}, "existing_proposal_id"?}` | Atomically creates and approves one proposal per source key; replay returns the same result; changed values conflict |
| `PATCH /proposals/{id}` | `{"status": "approved" \| "rejected"}` | Proposal. Approving a surge or incentive creates the rule straight away |
| `GET /observations` | | as today. **Deprecated**: kept until the stats worker replaces it |
| `GET /stats/zones?from=&to=&bucket=&zone=` | | Trip, wait and offer figures per zone and time bucket (below) |
| `GET /stats/flows?from=&to=` | | Trips per pickup zone → dropoff zone, all 9 pairs |
| `GET /stats/supply` | | Drivers per zone right now: `available`, `offered`, `on_trip`, `stale`, plus `waiting_trips` |
| `GET /stats/riders` | | Rider groups by last completed trip, spend per Bucharest month (this and last), tier retention. Totals only. Fields: [rider-discount-plan.md](rider-discount-plan.md), section 7 |
| `GET /stats/discounts?from=&to=` | | Grants, discounted trips per kind, win-back outcome, latest job run, budget this and last month. Default the last 7 days, at most 93. Totals only. Same section |

**Stats rules** (read-only, used by the MCP server and agent):
- `from`/`to`: ISO-8601 with an offset (`2026-11-03T08:00:00Z`; encode `+` as `%2B`). Default: the last 24 hours. `to` after now is cut at now. At most 7 days.
- `bucket`: `15m`, `1h` (default), `6h` or `1d`, aligned to UTC. Every zone × bucket is listed, with zeros if empty.
- A trip counts in the bucket of its `requested_at`, in its pickup zone. `arrivals` are completed trips whose **dropoff** is in the zone (nearest center, like pickup). Statuses are current, so a trip still underway counts in `open`.
- Rates (`unmatched_rate`, `cancel_rate`, `offer_reject_rate`, `offer_expiry_rate`) and `avg_wait_s`/`p90_wait_s` (`assigned_at − requested_at`) are `null` when there is nothing to divide by.
- `/stats/supply` is a snapshot: driver history isn't stored. `available` counts only AVAILABLE drivers with a position newer than `position_max_age_seconds` (the ones dispatch can use). `stale` counts AVAILABLE drivers without one.
- Errors: `400 invalid_request` (bad time, window, bucket), `400 unknown_zone`.

**Proposal rules:**
- `type` and `params` are optional. Without them, approving only records the decision.
- `surge`: `params` = `{"multiplier": 1.0–3.0, "starts_at", "ends_at"}`.
- `incentive`: `params` = `{"bonus_per_trip": 0–20, "starts_at", "ends_at"}`.
- Amounts have at most 2 decimals, and `ends_at` must be after `starts_at` and in the future.
- The incentive is a bonus for drivers: it doesn't change the rider's price.

**Rider discounts** ([rider-discount-plan.md](rider-discount-plan.md)): `core` grants them itself
from the current policy, every 10 minutes. Nobody approves single discounts, and the platform pays
for them.

| Call | Body | Returns |
|---|---|---|
| `GET /discount-policy` | | the current DiscountPolicy (also for the `READER` login) |
| `PUT /discount-policy` | every DiscountPolicy field except `id` and `created_at` | `200` the new version. Discounts already granted keep their terms. `400 invalid_request` names the bad field |
| `POST /discounts/run` | | Runs the discount job now: `{"ran_at", "policy_id", "enabled", "budget": {"month", "budget", "reserved", "remaining"}, "runs": [{"kind", "qualified", "granted", "blocked_by_budget", "skipped_active", "skipped_cooldown"}]}`. `runs` is empty while the policy is disabled |

```jsonc
// DiscountPolicy. Percentages 0–50 (above 0), caps 0–100 RON per trip (above 0), at most 2 decimals.
{"id": 1, "enabled": true, "monthly_budget_ron": 5000.00,
 "winback_inactive_days": 30, "winback_max_days": 90, "winback_min_trips": 3, "winback_percent": 15.00,
 "winback_max_ron": 10.00, "winback_trips": 2, "winback_valid_days": 14, "winback_cooldown_days": 90,
 "tier1_spend_ron": 150.00, "tier1_percent": 5.00, "tier1_max_ron": 3.00,
 "tier2_spend_ron": 300.00, "tier2_percent": 10.00, "tier2_max_ron": 10.00,
 "loyalty_trips": 10, "created_at": "…"}

// Discount: a grant to one rider. kind: winback | loyalty. tier (1 | 2) and period (the month it is
// valid for) are null for win-back. basis holds the numbers that qualified the rider.
{"id": "…", "rider_id": "…", "kind": "loyalty", "tier": 2, "percent": 10.00, "max_discount": 10.00,
 "max_trips": 10, "starts_at": "…", "ends_at": "…", "budget_month": "2026-12-01", "period": "2026-12-01",
 "policy_id": 1, "basis": {"month": "2026-11-01", "spend": 312.50}, "created_at": "…"}
```

## Gateway and notification additions

- `GET /api/places?q=` performs explicit Photon address search (3–200 characters), returning up to five
  `{lat,lon,label}` choices. Cached for 24 hours, at most one uncached query per second per gateway;
  `429` asks the user to wait, `503` leaves map selection usable.
- `GET /api/push-key` returns the worker's public VAPID key.
- `POST /api/push-subscriptions` accepts `{role,profile_id,subscription}` and upserts a browser's
  subscription. For Clerk sessions, `POST /api/push-unsubscribe` accepts
  `{endpoint,role,profile_id}` and the gateway verifies ownership of the profile. Endpoints are restricted to supported public browser push providers.
- `GET /pending-decisions` is an internal agent endpoint used by the gateway recovery loop; it is
  not proxied to browsers. Approval intent cannot be changed to rejection. Transient failures remain
  `applying`; definite core refusals become `failed` with an operator retry action. The agent has no
  route to core and never sends the approval itself.
- Trip JSON now also includes `driver_bonus`, `incentive_id`, `distance_meters`, `duration_seconds`,
  `distance_source`, `pickup_label`, and `dropoff_label`. Fare is locked on acceptance using the
  distance stored at booking. Historic trips can have null distance/duration.
- Trip JSON also includes `fare_before_discount` and `discount_amount` (preparing rider discounts, see
  [rider-discount-plan.md](rider-discount-plan.md)), and `discount_id`. `price` is what the rider
  pays, and `driver_fare` is the driver’s share after commission. These amounts are set on acceptance. Without a discount, `discount_amount` is 0 and `discount_id` is null.
  Trips accepted before discounts existed have a null `fare_before_discount`. `estimated_price` in
  `GET /drivers/{id}/offer` estimates the driver’s share after the best available discount and commission.

## Events (RabbitMQ)

Exchange `unter.events` (topic). The routing key is the event `kind`. Each message:

```json
{"id": "<event id>", "kind": "trip.assigned", "data": { … }}
```

Events arrive in the order they happened, within a second or two. They can arrive **more than once**: skip ids you've already seen.

| `kind` | `data` |
|---|---|
| `trip.requested` · `trip.assigned` · `trip.picked_up` · `trip.completed` · `trip.cancelled` · `trip.unmatched` | `{"trip"}`, the full Trip after the change |
| `trip.offered` · `trip.offer_rejected` · `trip.offer_expired` | `{"trip", "offer"}`. `offer_rejected` also covers a driver going offline |
| `driver.created` · `driver.status_changed` | `{"driver", "previous_status"}` |
| `driver.zone_changed` | `{"driver", "previous_zone"}`. Sent only when a driver moves into another zone, not on every position update |
| `surge.changed` · `incentive.changed` | `{"surge_rule"}` / `{"incentive"}` |
| `proposal.created` | the Proposal itself |
| `report.ready` | Published by the **agent**, not core, from its own outbox (same envelope). The whole report plus `report_id`, `run_id`, `source` (`manual`/`schedule`), `recipients` and `kind` (`zones` or `riders`; see [rider-discount-plan.md](rider-discount-plan.md), section 9). See [surge-incentive-agent-plan.md](surge-incentive-agent-plan.md) |
| `proposal.decided` | `{"proposal"}` |
| `rider.discount_granted` | `{"discount"}`, the new Discount |
| `discount.policy_changed` | `{"policy"}`, the new DiscountPolicy version |

Every event carries everything needed to process it, so consumers never have to call `core` back. For example, wait time is `assigned_at − requested_at` on the trip, and driver supply per zone comes from `driver.*` events.

**Subscribing:**
- **Your own queue:** declare a durable queue for your service, bound to `unter.events` with the routing keys you need (e.g. `trip.*`, `driver.*`, or `#` for everything). Don't read from `unter.activity`: that's the worker's queue, and sharing it would take messages away from it.
- **No history:** RabbitMQ only delivers events published after your queue exists. While your service is down, a durable queue keeps them for you. For anything older, read the current state from the REST endpoints.
- **Access:** in the cluster only `core`, the worker, the agent (publishes `report.ready`) and the mailer (consumes it) may connect to RabbitMQ today. A new consumer needs a network-policy entry, a manifest and the RabbitMQ credentials (ask Andy). RabbitMQ isn't reachable from outside the cluster, so apps poll the REST endpoints instead.
