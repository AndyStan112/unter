import type { DiscountPolicy } from '../types/dashboard';

/** The default policy, as GET /api/discount-policy returns it; for tests. */
export const POLICY: DiscountPolicy = {
  id: 3,
  enabled: true,
  monthly_budget_ron: 5000,
  winback_inactive_days: 30,
  winback_max_days: 90,
  winback_min_trips: 3,
  winback_percent: 15,
  winback_max_ron: 10,
  winback_trips: 2,
  winback_valid_days: 14,
  winback_cooldown_days: 90,
  tier1_spend_ron: 150,
  tier1_percent: 5,
  tier1_max_ron: 3,
  tier2_spend_ron: 300,
  tier2_percent: 10,
  tier2_max_ron: 10,
  loyalty_trips: 10,
  created_at: '2026-12-05T10:00:00Z',
};
