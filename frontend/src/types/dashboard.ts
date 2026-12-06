/** The agent's report kinds: surge and incentive proposals per zone, and riders with their discounts. */
export type ReportKind = 'zones' | 'riders';
export interface Schedule {
  kind: ReportKind;
  cron: string;
  timezone: string;
  enabled: boolean;
  /** Zone report window. */
  window_hours: number;
  /** Rider report window. */
  window_days: number;
  recipients: string[];
  next_at: string | null;
  model: string;
  mode: string;
  max_daily_runs: number;
}
export interface Observation {
  zone: string;
  demand: number;
  drivers: number;
  wait_minutes: number;
}
export interface Run {
  id: string;
  kind: ReportKind;
  status: string;
  source: string;
  started_at: string;
  model: string;
  mode: string;
  tool_calls: string[];
  result?: string;
  error?: string;
}
export interface ProposalParams {
  multiplier?: number;
  bonus_per_trip?: number;
  starts_at: string;
  ends_at: string;
}
export interface Proposal {
  id: string;
  zone: string;
  type: 'surge' | 'incentive' | null;
  params: ProposalParams;
  reason: string;
  status: string;
  rule?: string;
}
export interface ZoneMetrics {
  zone: string;
  requests: number;
  requests_per_hour: number;
  unmatched_rate: number | null;
  cancel_rate: number | null;
  worst_p90_wait_s: number | null;
  net_flow: number;
  supply_now?: { available: number };
  demand_supply_ratio: number | null;
}
export interface Delivery {
  status: string;
  last_error?: string;
}
export interface Report {
  id: string;
  created_at: string;
  published: boolean;
  report: {
    summary: string;
    proposals: Proposal[];
    explained_by: string;
    model: string;
    window: { from: string; to: string };
    zones: ZoneMetrics[];
    skipped: { zone: string; reason: string }[];
  };
  delivery?: Delivery;
  decisions?: Record<string, { status: string; error?: string; core_proposal_id?: string }>;
}
export interface ActivityEvent {
  id: string;
  kind: string;
  created_at: string;
  payload: unknown;
}

/** GET /api/discount-policy: the current version. PUT sends the same fields without id and created_at. */
export interface DiscountPolicy {
  id: number;
  enabled: boolean;
  monthly_budget_ron: number;
  winback_inactive_days: number;
  winback_max_days: number;
  winback_min_trips: number;
  winback_percent: number;
  winback_max_ron: number;
  winback_trips: number;
  winback_valid_days: number;
  winback_cooldown_days: number;
  tier1_spend_ron: number;
  tier1_percent: number;
  tier1_max_ron: number;
  tier2_spend_ron: number;
  tier2_percent: number;
  tier2_max_ron: number;
  loyalty_trips: number;
  created_at: string;
}
export type PolicyField = Exclude<keyof DiscountPolicy, 'id' | 'created_at'>;
export interface MonthBudget {
  month: string;
  budget: number;
  reserved: number;
  spent: number;
  remaining: number;
  projected_spend: number | null;
}
export interface MonthSpend {
  month: string;
  rode: number;
  below_tier1: number;
  near_tier1: number;
  tier1: number;
  near_tier2: number;
  tier2: number;
  total_spend: number;
  median_spend: number | null;
}
export interface KindTrips {
  discounted_trips: number;
  fare_total: number;
  discount_total: number;
  avg_discount: number | null;
  discount_share: number | null;
  cap_hits: number;
  cap_hit_rate: number | null;
}
export interface RiderCohorts {
  as_of: string;
  policy_id: number;
  riders: {
    total: number;
    new_30d: number;
    never_rode: number;
    active: number;
    at_risk: number;
    lapsed_winback_eligible: number;
    lapsed_too_few_trips: number;
    gone: number;
  };
  last_month: MonthSpend;
  this_month: MonthSpend;
  tier_retention: {
    last_month_tiered: number;
    riding_this_month: number;
    requalified_so_far: number;
  };
}
export interface DiscountActivity {
  granted: { winback: number; loyalty_tier1: number; loyalty_tier2: number };
  trips: { winback: KindTrips; loyalty: KindTrips };
  winback_outcome: {
    ended: number;
    used: number;
    used_fully: number;
    unused: number;
    followed_up: number;
    rode_again_30d: number;
  };
}
/** GET /api/stats/discounts (default: the last 7 days). */
export interface DiscountStats extends DiscountActivity {
  from: string;
  to: string;
  budget: { this_month: MonthBudget; last_month: MonthBudget };
}
export interface Warning {
  id: string;
  metrics: Record<string, string | number | boolean | null>;
}
/** A rider report: totals and warnings, nothing to approve (core applies discounts on its own). */
export interface RiderReport {
  id: string;
  created_at: string;
  published: boolean;
  report: {
    kind: 'riders';
    summary: string;
    explained_by: string;
    model: string | null;
    window: { from: string; to: string; days: number };
    cohorts: RiderCohorts;
    discounts: DiscountActivity;
    budget: { this_month: MonthBudget; last_month: MonthBudget };
    policy: DiscountPolicy;
    warnings: Warning[];
  };
  delivery?: Delivery;
}
