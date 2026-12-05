-- Rider usage summary, kept up to date by trip completion. trips remains the source of truth;
-- these columns let the discount job find inactive riders without scanning trips.
ALTER TABLE riders
  ADD COLUMN last_completed_at timestamptz,
  ADD COLUMN completed_trips integer NOT NULL DEFAULT 0 CHECK (completed_trips >= 0);

UPDATE riders r SET last_completed_at = t.last, completed_trips = t.n
FROM (SELECT rider_id, max(completed_at) AS last, count(*) AS n
      FROM trips WHERE status = 'COMPLETED' GROUP BY rider_id) t
WHERE t.rider_id = r.id;

CREATE INDEX riders_last_completed ON riders (last_completed_at) WHERE last_completed_at IS NOT NULL;

-- price stays what the rider pays. fare_before_discount is what the driver earns; the platform pays
-- discount_amount. Trips assigned before this migration keep a null fare_before_discount.
ALTER TABLE trips
  ADD COLUMN fare_before_discount numeric(10,2),
  ADD COLUMN discount_amount numeric(10,2) NOT NULL DEFAULT 0 CHECK (discount_amount >= 0),
  ADD CONSTRAINT trips_discounted_price CHECK (
    fare_before_discount IS NULL OR (price IS NOT NULL AND price = fare_before_discount - discount_amount));

-- Monthly spend per rider (loyalty discounts).
CREATE INDEX trips_completed_month ON trips (completed_at) WHERE status = 'COMPLETED';
