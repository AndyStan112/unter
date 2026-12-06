import { afterEach, expect, it, vi } from 'vitest';
import { ridePlan } from './ridePlanning';

const plan = (fare: number) => ({
  route: {},
  fare,
  fare_before_discount: 12.5,
  discount_amount: 12.5 - fare,
});
function backend(unknownRider = false) {
  const fetcher = vi.fn(async (_url: string, options: RequestInit) => {
    const body = JSON.parse(String(options.body));
    if (body.rider_id && unknownRider)
      return new Response(JSON.stringify({ error: 'unknown_rider', message: 'Unknown rider' }), {
        status: 400,
      });
    return new Response(JSON.stringify(plan(body.rider_id ? 10.62 : 12.5)));
  });
  vi.stubGlobal('fetch', fetcher);
  return fetcher;
}
afterEach(() => vi.unstubAllGlobals());

it('asks for the rider’s fare, cached per rider', async () => {
  const fetcher = backend();
  const a = { lat: 45.1, lon: 21.1 },
    b = { lat: 45.2, lon: 21.2 };
  expect((await ridePlan(a, b, 'r1')).fare).toBe(10.62);
  expect(JSON.parse(String(fetcher.mock.calls[0][1].body)).rider_id).toBe('r1');
  expect((await ridePlan(a, b)).fare).toBe(12.5);
  await ridePlan(a, b, 'r1');
  expect(fetcher).toHaveBeenCalledTimes(2);
});

it('falls back to the plain estimate for a rider core doesn’t know', async () => {
  const fetcher = backend(true);
  const value = await ridePlan({ lat: 46.1, lon: 22.1 }, { lat: 46.2, lon: 22.2 }, 'gone');
  expect(value.fare).toBe(12.5);
  expect(fetcher).toHaveBeenCalledTimes(2);
});
