ALTER TABLE riders ADD COLUMN clerk_subject text UNIQUE;
ALTER TABLE drivers ADD COLUMN clerk_subject text UNIQUE;
ALTER TABLE trips ADD COLUMN driver_fare numeric(12,2) CHECK (driver_fare >= 0),
  ADD COLUMN commission numeric(12,2) CHECK (commission >= 0),
  ADD COLUMN paid boolean NOT NULL DEFAULT false;
UPDATE trips t SET driver_fare=e.fare FROM driver_earnings e WHERE e.trip_id=t.id;
UPDATE trips SET driver_fare=price-round(price*0.10,2), commission=round(price*0.10,2)
  WHERE status IN ('ASSIGNED','PICKED_UP') AND price IS NOT NULL;

CREATE TABLE trip_payments (
  trip_id uuid PRIMARY KEY REFERENCES trips(id),
  attempt_id uuid NOT NULL UNIQUE,
  stripe_session_id text UNIQUE,
  created_at timestamptz NOT NULL DEFAULT now(),
  paid_at timestamptz,
  expired boolean NOT NULL DEFAULT false
);
