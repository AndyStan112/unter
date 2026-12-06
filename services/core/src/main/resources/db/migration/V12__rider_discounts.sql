-- Automatic rider discounts (docs/rider-discount-plan.md). core grants them from the newest policy;
-- the platform pays them. Policies are insert-only: every grant names the version that created it.
CREATE TABLE discount_policy (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  enabled boolean NOT NULL DEFAULT true,
  monthly_budget_ron numeric(10,2) NOT NULL DEFAULT 5000 CHECK (monthly_budget_ron BETWEEN 0 AND 1000000),
  winback_inactive_days integer NOT NULL DEFAULT 30 CHECK (winback_inactive_days BETWEEN 1 AND 365),
  winback_max_days integer NOT NULL DEFAULT 90 CHECK (winback_max_days <= 730),
  winback_min_trips integer NOT NULL DEFAULT 3 CHECK (winback_min_trips BETWEEN 1 AND 1000),
  winback_percent numeric(4,2) NOT NULL DEFAULT 15 CHECK (winback_percent > 0 AND winback_percent <= 50),
  winback_max_ron numeric(6,2) NOT NULL DEFAULT 10 CHECK (winback_max_ron > 0 AND winback_max_ron <= 100),
  winback_trips integer NOT NULL DEFAULT 2 CHECK (winback_trips BETWEEN 1 AND 100),
  winback_valid_days integer NOT NULL DEFAULT 14 CHECK (winback_valid_days BETWEEN 1 AND 90),
  winback_cooldown_days integer NOT NULL DEFAULT 90 CHECK (winback_cooldown_days BETWEEN 0 AND 730),
  tier1_spend_ron numeric(10,2) NOT NULL DEFAULT 150 CHECK (tier1_spend_ron > 0),
  tier1_percent numeric(4,2) NOT NULL DEFAULT 5 CHECK (tier1_percent > 0 AND tier1_percent <= 50),
  tier1_max_ron numeric(6,2) NOT NULL DEFAULT 3 CHECK (tier1_max_ron > 0 AND tier1_max_ron <= 100),
  tier2_spend_ron numeric(10,2) NOT NULL DEFAULT 300 CHECK (tier2_spend_ron <= 1000000),
  tier2_percent numeric(4,2) NOT NULL DEFAULT 10 CHECK (tier2_percent > 0 AND tier2_percent <= 50),
  tier2_max_ron numeric(6,2) NOT NULL DEFAULT 10 CHECK (tier2_max_ron > 0 AND tier2_max_ron <= 100),
  loyalty_trips integer NOT NULL DEFAULT 10 CHECK (loyalty_trips BETWEEN 1 AND 100),
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (winback_max_days > winback_inactive_days),
  CHECK (tier2_spend_ron > tier1_spend_ron)
);
INSERT INTO discount_policy DEFAULT VALUES;

-- A grant: percent off, at most max_discount RON per trip, for max_trips trips between starts_at and
-- ends_at. Its uses are the trips that reference it and weren't cancelled or left unmatched (see
-- rider_discount_uses), so a cancelled trip gives its use back.
CREATE TABLE rider_discounts (
  id uuid PRIMARY KEY,
  rider_id uuid NOT NULL REFERENCES riders(id),
  kind text NOT NULL CHECK (kind IN ('winback','loyalty')),
  tier smallint CHECK (tier IN (1,2)),
  percent numeric(4,2) NOT NULL CHECK (percent > 0 AND percent <= 50),
  max_discount numeric(6,2) NOT NULL CHECK (max_discount > 0),
  max_trips integer NOT NULL CHECK (max_trips >= 1),
  starts_at timestamptz NOT NULL,
  ends_at timestamptz NOT NULL CHECK (ends_at > starts_at),
  budget_month date NOT NULL,          -- first day of the Bucharest month whose budget it counts against
  period date,                         -- loyalty: the Bucharest month it is valid for
  policy_id bigint NOT NULL REFERENCES discount_policy(id),
  basis jsonb NOT NULL,                -- the numbers that qualified the rider
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((kind = 'loyalty') = (tier IS NOT NULL)),
  CHECK ((kind = 'loyalty') = (period IS NOT NULL))
);
CREATE UNIQUE INDEX one_loyalty_discount_per_month ON rider_discounts (rider_id, period) WHERE kind = 'loyalty';
CREATE INDEX rider_discounts_rider ON rider_discounts (rider_id, ends_at);
CREATE INDEX rider_discounts_budget ON rider_discounts (budget_month);

ALTER TABLE trips
  ADD COLUMN discount_id uuid REFERENCES rider_discounts(id),
  ADD CONSTRAINT trips_discount_consistent CHECK ((discount_id IS NULL) = (discount_amount = 0));
CREATE INDEX trips_discount ON trips (discount_id) WHERE discount_id IS NOT NULL;

CREATE VIEW rider_discount_uses AS
SELECT d.*, coalesce(u.uses, 0) AS uses, coalesce(u.used, 0) AS used
FROM rider_discounts d
LEFT JOIN LATERAL (SELECT count(*) AS uses, sum(t.discount_amount) AS used FROM trips t
                   WHERE t.discount_id = d.id AND t.status NOT IN ('CANCELLED','UNMATCHED')) u ON true;

-- One row per kind per job run: qualified = granted + blocked_by_budget + skipped_active + skipped_cooldown.
CREATE TABLE discount_runs (
  id uuid PRIMARY KEY,
  ran_at timestamptz NOT NULL DEFAULT now(),
  policy_id bigint NOT NULL REFERENCES discount_policy(id),
  kind text NOT NULL CHECK (kind IN ('winback','loyalty')),
  qualified integer NOT NULL,
  granted integer NOT NULL,
  blocked_by_budget integer NOT NULL,
  skipped_active integer NOT NULL,
  skipped_cooldown integer NOT NULL,
  CHECK (qualified = granted + blocked_by_budget + skipped_active + skipped_cooldown)
);
CREATE INDEX discount_runs_ran ON discount_runs (ran_at DESC);
