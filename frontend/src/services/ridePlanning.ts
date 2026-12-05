import { ApiError, api } from './api';
import type { Point, RidePlan } from '../types/ride';
const cache = new Map<string, { at: number; value: Promise<RidePlan> }>();
/** The route and fare; with a rider, the fare after their best discount (core decides which). */
export function ridePlan(pickup: Point, dropoff: Point, riderId?: string): Promise<RidePlan> {
  const key = [pickup.lat, pickup.lon, dropoff.lat, dropoff.lon]
    .map((n) => n.toFixed(4))
    .concat(riderId || '')
    .join(',');
  const saved = cache.get(key);
  if (saved && Date.now() - saved.at < 30000) return saved.value;
  const value = api<RidePlan>('ride-plan', 'POST', {
    pickup,
    dropoff,
    ...(riderId ? { rider_id: riderId } : {}),
  }).catch((error) => {
    // A profile core doesn't know (for example from another environment) still gets a plain estimate.
    if (riderId && error instanceof ApiError && error.code === 'unknown_rider')
      return ridePlan(pickup, dropoff);
    throw error;
  });
  cache.set(key, { at: Date.now(), value });
  if (cache.size > 64) cache.delete(cache.keys().next().value!);
  value.catch(() => cache.delete(key));
  return value;
}
