import type { Point, Role, Trip, TripStatus, Zone } from '../types/ride';
export const isTerminal = (trip: Trip | null) =>
  !trip || ['COMPLETED', 'CANCELLED', 'UNMATCHED'].includes(trip.status);
export const canCancel = (trip: Trip) =>
  ['AWAITING_PAYMENT', 'REQUESTED', 'OFFERED', 'ASSIGNED'].includes(trip.status);
const labels: Record<TripStatus, string> = {
  AWAITING_PAYMENT: 'Pay to request a driver',
  REQUESTED: 'Finding your driver',
  OFFERED: 'Finding your driver',
  ASSIGNED: 'Your driver is on the way',
  PICKED_UP: 'Enjoy the ride',
  COMPLETED: 'You’ve arrived',
  CANCELLED: 'Ride cancelled',
  UNMATCHED: 'No driver available',
};
export const tripLabel = (trip: Trip, role: Role) =>
  role === 'driver' && trip.status === 'ASSIGNED'
    ? 'Head to pickup'
    : role === 'driver' && trip.status === 'PICKED_UP'
      ? 'Head to destination'
      : labels[trip.status];
export function pointLabel(point: Point, zones: Zone[]) {
  return (
    zones.find(
      (z) => Math.abs(z.lat - point.lat) < 0.00001 && Math.abs(z.lon - point.lon) < 0.00001,
    )?.name || `${point.lat.toFixed(4)}, ${point.lon.toFixed(4)}`
  );
}
export const samePoint = (a: Point, b: Point) => a.lat === b.lat && a.lon === b.lon;
