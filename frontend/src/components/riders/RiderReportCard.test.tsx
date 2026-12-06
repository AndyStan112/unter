import { cleanup, render, screen } from '@testing-library/react';
import { ThemeProvider } from '@mui/material';
import { afterEach, expect, it } from 'vitest';
import theme from '../../theme/theme';
import { POLICY } from '../../services/discounts.fixtures';
import type { KindTrips, MonthSpend, RiderReport } from '../../types/dashboard';
import { RiderReportCard } from './RiderReportCard';

const spend = (month: string): MonthSpend => ({
  month,
  rode: 100,
  below_tier1: 70,
  near_tier1: 10,
  tier1: 20,
  near_tier2: 4,
  tier2: 10,
  total_spend: 12000,
  median_spend: 90,
});
const trips: KindTrips = {
  discounted_trips: 10,
  fare_total: 200,
  discount_total: 20,
  avg_discount: 2,
  discount_share: 0.1,
  cap_hits: 2,
  cap_hit_rate: 0.2,
};
const budget = (month: string) => ({
  month,
  budget: 5000,
  reserved: 4500,
  spent: 300,
  remaining: 500,
  projected_spend: 1860,
});
const ROW: RiderReport = {
  id: 'r-1',
  created_at: '2026-12-05T12:00:00Z',
  published: true,
  delivery: { status: 'sent' },
  report: {
    kind: 'riders',
    summary: 'Most riders are active.',
    explained_by: 'template',
    model: null,
    window: { from: '2026-11-28T12:00:00Z', to: '2026-12-05T12:00:00Z', days: 7 },
    cohorts: {
      as_of: '2026-12-05T12:00:00Z',
      policy_id: 3,
      riders: {
        total: 200,
        new_30d: 20,
        never_rode: 30,
        active: 100,
        at_risk: 20,
        lapsed_winback_eligible: 15,
        lapsed_too_few_trips: 10,
        gone: 25,
      },
      last_month: spend('2026-11-01'),
      this_month: spend('2026-12-01'),
      tier_retention: { last_month_tiered: 30, riding_this_month: 20, requalified_so_far: 0 },
    },
    discounts: {
      granted: { winback: 6, loyalty_tier1: 20, loyalty_tier2: 10 },
      trips: { winback: trips, loyalty: trips },
      winback_outcome: {
        ended: 25,
        used: 10,
        used_fully: 4,
        unused: 15,
        followed_up: 3,
        rode_again_30d: 2,
      },
    },
    budget: { this_month: budget('2026-12-01'), last_month: budget('2026-11-01') },
    policy: POLICY,
    warnings: [{ id: 'budget_pace', metrics: { reserved: 4500, reserved_share: 0.9 } }],
  },
};
afterEach(cleanup);

it('shows the summary, the warnings and the totals, and nothing to approve', () => {
  render(
    <ThemeProvider theme={theme}>
      <RiderReportCard row={ROW} />
    </ThemeProvider>,
  );
  expect(screen.getByText('Most riders are active.')).toBeTruthy();
  expect(screen.getByText('The monthly budget is filling up')).toBeTruthy();
  expect(screen.getByText('reserved 4,500.00 RON, reserved share 90%')).toBeTruthy();
  expect(screen.getByText('Win-back eligible')).toBeTruthy();
  expect(screen.getByText('Loyalty granted').nextSibling?.textContent).toBe('30');
  expect(screen.getByText('Emailed')).toBeTruthy();
  expect(screen.queryByRole('button', { name: /approve|reject/i })).toBeNull();
});

it('says when there are no warnings', () => {
  render(
    <ThemeProvider theme={theme}>
      <RiderReportCard row={{ ...ROW, report: { ...ROW.report, warnings: [] } }} />
    </ThemeProvider>,
  );
  expect(screen.getByText('No warnings.')).toBeTruthy();
});
