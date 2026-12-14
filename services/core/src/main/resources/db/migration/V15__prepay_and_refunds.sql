-- Pre-ride payment and cancellation refund tracking.
-- Trips created in payment-required mode start in AWAITING_PAYMENT with their fare locked and
-- move to REQUESTED only once Stripe confirms payment. Paid trips that are cancelled or left
-- unmatched are marked with refund_status = 'PENDING' so operators can refund them.

ALTER TABLE trips DROP CONSTRAINT IF EXISTS trips_status_check;
ALTER TABLE trips ADD CONSTRAINT trips_status_check
  CHECK (status IN ('AWAITING_PAYMENT','REQUESTED','OFFERED','ASSIGNED','PICKED_UP','COMPLETED','CANCELLED','UNMATCHED'));

DROP INDEX IF EXISTS one_open_trip_per_rider;
CREATE UNIQUE INDEX one_open_trip_per_rider ON trips (rider_id)
  WHERE status IN ('AWAITING_PAYMENT','REQUESTED','OFFERED','ASSIGNED','PICKED_UP');

ALTER TABLE trips
  ADD COLUMN payment_required boolean NOT NULL DEFAULT false,
  ADD COLUMN refund_status text CHECK (refund_status IN ('PENDING','REFUNDED')),
  ADD COLUMN refund_requested_at timestamptz,
  ADD COLUMN refunded_at timestamptz,
  ADD COLUMN refunded_by text;

CREATE INDEX trips_refund_status ON trips (refund_status, refund_requested_at DESC)
  WHERE refund_status IS NOT NULL;
