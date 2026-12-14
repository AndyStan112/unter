import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { TripPayment } from './TripPayment';
import { canCancel, isTerminal } from '../../services/rideState';
import type { Trip } from '../../types/ride';

vi.mock('../../app/AuthGate', () => ({
  useAccount: () => ({ id: 'u1', email: 'rider@example.com', roles: ['passenger'], profiles: {} }),
}));

function makeTrip(overrides: Partial<Trip> = {}): Trip {
  return {
    id: 't1',
    rider_id: 'r1',
    driver_id: null,
    zone: 'Centru',
    pickup: { lat: 45.75, lon: 21.22 },
    dropoff: { lat: 45.76, lon: 21.24 },
    status: 'AWAITING_PAYMENT',
    price: 25,
    paid: false,
    surge_multiplier: 1,
    ...overrides,
  };
}

afterEach(cleanup);

describe('pre-ride payment and refund status', () => {
  it('shows Pay with Stripe only while awaiting payment', () => {
    render(<TripPayment trip={makeTrip()} />);
    expect(screen.getByRole('button', { name: 'Pay with Stripe' })).toBeTruthy();

    cleanup();
    const { container } = render(<TripPayment trip={makeTrip({ status: 'COMPLETED', paid: false })} />);
    expect(container.textContent).toBe('');
  });

  it('shows Paid, Refund pending, and Refunded chips', () => {
    render(<TripPayment trip={makeTrip({ status: 'REQUESTED', paid: true })} />);
    expect(screen.getByText('Paid')).toBeTruthy();

    cleanup();
    render(
      <TripPayment
        trip={makeTrip({ status: 'CANCELLED', paid: true, refund_status: 'PENDING' })}
      />,
    );
    expect(screen.getByText('Refund pending')).toBeTruthy();

    cleanup();
    render(
      <TripPayment
        trip={makeTrip({ status: 'CANCELLED', paid: true, refund_status: 'REFUNDED' })}
      />,
    );
    expect(screen.getByText('Refunded')).toBeTruthy();
  });

  it('treats AWAITING_PAYMENT as active and cancellable', () => {
    const trip = makeTrip({ status: 'AWAITING_PAYMENT' });
    expect(isTerminal(trip)).toBe(false);
    expect(canCancel(trip)).toBe(true);
  });
});
