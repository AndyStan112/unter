export interface Point {
  label?: string;
  lat: number;
  lon: number;
}
export interface Zone extends Point {
  name: string;
}
export type Role = 'passenger' | 'driver';
export interface Profile {
  id: string;
  name: string;
}
export interface Driver extends Profile {
  status: 'OFFLINE' | 'AVAILABLE' | 'OFFERED' | 'ON_TRIP';
  current_trip_id: string | null;
  position: Point | null;
  position_updated_at: string | null;
  zone: string | null;
}
export type TripStatus =
  | 'AWAITING_PAYMENT'
  | 'REQUESTED'
  | 'OFFERED'
  | 'ASSIGNED'
  | 'PICKED_UP'
  | 'COMPLETED'
  | 'CANCELLED'
  | 'UNMATCHED';
export type RefundStatus = 'PENDING' | 'REFUNDED';
export interface Trip {
  id: string;
  rider_id: string;
  driver_id: string | null;
  zone: string;
  pickup: Point;
  dropoff: Point;
  status: TripStatus;
  /** What the rider pays: fare_before_discount - discount_amount. Fixed when booked. */
  price: number | null;
  driver_fare?: number | null;
  paid?: boolean;
  payment_required?: boolean;
  refund_status?: RefundStatus | null;
  refund_requested_at?: string | null;
  refunded_at?: string | null;
  refunded_by?: string | null;
  /** Fare before rider discounts. */
  fare_before_discount?: number | null;
  discount_amount?: number;
  discount_id?: string | null;
  surge_multiplier: number | null;
  driver_bonus?: number;
  incentive_id?: string | null;
  distance_meters?: number | null;
  duration_seconds?: number | null;
  distance_source?: string;
  pickup_label?: string | null;
  dropoff_label?: string | null;
  requested_at?: string;
}
export interface DriverOffer {
  offer: { id: string; expires_at: string; status: string };
  trip: Trip;
  estimated_price: number;
}
export interface RideSession {
  profiles: Partial<Record<Role, Profile>>;
  tripIds: Partial<Record<Role, string>>;
  role?: Role;
}

export interface RoadRoute {
  distance_meters: number;
  duration_seconds: number | null;
  source: 'road' | 'straight_line';
  geometry: Point[];
  steps: {
    instruction: string;
    distance_meters: number;
    duration_seconds: number;
    position: Point;
  }[];
  warning: string | null;
}
/** A discount of the rider's, as it applies to one fare. */
export interface AppliedDiscount {
  id: string;
  kind: 'winback' | 'loyalty';
  tier: number | null;
  percent: number;
  max_discount: number;
  amount: number;
}
/** GET /riders/{id}/discounts: a usable discount. A ride uses only the largest one for its fare. */
export interface RiderDiscount {
  id: string;
  kind: 'winback' | 'loyalty';
  tier: number | null;
  percent: number;
  max_discount: number;
  max_trips: number;
  trips_left: number;
  starts_at: string;
  ends_at: string;
}
export interface RidePlan {
  route: RoadRoute;
  /** What the rider would pay; with a rider, after their best discount. A preview until a driver accepts. */
  fare: number;
  fare_before_discount: number;
  discount_amount: number;
  discount: AppliedDiscount | null;
  surge_multiplier: number;
  currency: 'RON';
  payment_mode: 'mock';
}
export interface DriverEarnings {
  completed_trips: number;
  fares: number;
  bonuses: number;
  balance: number;
  today: number;
  currency: 'RON';
  mode: 'mock' | 'recorded';
  entries: { trip_id: string; fare: number; bonus: number; total: number; settled_at: string }[];
}
