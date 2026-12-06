import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { DiscountBanner, discountDetail, discountTitle } from './DiscountBanner';
import type { RiderDiscount } from '../../types/ride';

const WINBACK: RiderDiscount = {
  id: 'g1',
  kind: 'winback',
  tier: null,
  percent: 15,
  max_discount: 10,
  max_trips: 2,
  trips_left: 2,
  starts_at: '2026-12-01T00:00:00Z',
  ends_at: '2026-12-15T12:00:00Z',
};
const LOYALTY: RiderDiscount = {
  ...WINBACK,
  id: 'g2',
  kind: 'loyalty',
  tier: 2,
  percent: 7.5,
  trips_left: 1,
};
afterEach(cleanup);

it('words each discount for the rider', () => {
  expect(discountTitle(WINBACK)).toBe('15% off your next 2 rides');
  expect(discountTitle(LOYALTY)).toBe('7.5% off your next ride');
  expect(discountDetail(WINBACK)).toBe('Welcome back · up to 10.00 RON a ride · until 15 Dec');
  // Ends at midnight Bucharest on 1 Jan: the last day to use it is 31 Dec.
  expect(discountDetail({ ...LOYALTY, ends_at: '2026-12-31T22:00:00Z' })).toBe(
    'Thanks for riding with us · up to 10.00 RON a ride · until 31 Dec',
  );
});

it('shows nothing without discounts, and explains which one a ride uses when there are several', () => {
  const { container } = render(<DiscountBanner discounts={[]} />);
  expect(container.textContent).toBe('');
  render(<DiscountBanner discounts={[WINBACK, LOYALTY]} />);
  expect(screen.getByText('15% off your next 2 rides')).toBeTruthy();
  expect(screen.getByText('Each ride uses the discount worth the most on its fare.')).toBeTruthy();
});
