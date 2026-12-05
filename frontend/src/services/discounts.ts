import type { DiscountPolicy, PolicyField, Warning } from '../types/dashboard';

export interface FieldSpec {
  key: Exclude<PolicyField, 'enabled'>;
  label: string;
  unit: 'RON' | '%' | 'days' | 'trips';
  group: 'budget' | 'winback' | 'loyalty';
  min: number;
  /** Whether `min` itself is allowed (core: "at least" or "above"). */
  minAllowed: boolean;
  max: number;
  /** Money and percentages take 2 decimals; counts and days are whole numbers. */
  decimals: 0 | 2;
  help?: string;
}
const money = (
  key: FieldSpec['key'],
  label: string,
  group: FieldSpec['group'],
  max = 100,
  help?: string,
) =>
  ({
    key,
    label,
    unit: 'RON',
    group,
    min: 0,
    minAllowed: false,
    max,
    decimals: 2,
    help,
  }) as FieldSpec;
const percent = (key: FieldSpec['key'], label: string, group: FieldSpec['group']) =>
  ({ key, label, unit: '%', group, min: 0, minAllowed: false, max: 50, decimals: 2 }) as FieldSpec;
const whole = (
  key: FieldSpec['key'],
  label: string,
  unit: FieldSpec['unit'],
  group: FieldSpec['group'],
  min: number,
  max: number,
  help?: string,
) => ({ key, label, unit, group, min, minAllowed: true, max, decimals: 0, help }) as FieldSpec;

/** Every editable number, with the limits core's PUT /discount-policy enforces (Discounts.savePolicy). */
export const POLICY_FIELDS: FieldSpec[] = [
  {
    ...money('monthly_budget_ron', 'Monthly budget', 'budget', 1_000_000),
    minAllowed: true,
    help: 'One pool for win-back and loyalty discounts, per Bucharest calendar month.',
  },
  whole('winback_inactive_days', 'Inactive for at least', 'days', 'winback', 1, 365),
  whole(
    'winback_max_days',
    'Inactive for at most',
    'days',
    'winback',
    2,
    730,
    'Riders gone longer get nothing.',
  ),
  whole('winback_min_trips', 'Completed trips at least', 'trips', 'winback', 1, 1000),
  percent('winback_percent', 'Discount', 'winback'),
  money('winback_max_ron', 'Cap per trip', 'winback'),
  whole('winback_trips', 'Discounted trips', 'trips', 'winback', 1, 100),
  whole('winback_valid_days', 'Valid for', 'days', 'winback', 1, 90),
  whole(
    'winback_cooldown_days',
    'Cooldown',
    'days',
    'winback',
    0,
    730,
    'Days before a rider can get another win-back.',
  ),
  money(
    'tier1_spend_ron',
    'Tier 1 from',
    'loyalty',
    1_000_000,
    'Spend in the previous month, before discounts.',
  ),
  percent('tier1_percent', 'Tier 1 discount', 'loyalty'),
  money('tier1_max_ron', 'Tier 1 cap per trip', 'loyalty'),
  money('tier2_spend_ron', 'Tier 2 from', 'loyalty', 1_000_000),
  percent('tier2_percent', 'Tier 2 discount', 'loyalty'),
  money('tier2_max_ron', 'Tier 2 cap per trip', 'loyalty'),
  whole('loyalty_trips', 'Discounted trips a month', 'trips', 'loyalty', 1, 100),
];
export const POLICY_KEYS: PolicyField[] = ['enabled', ...POLICY_FIELDS.map((f) => f.key)];

export type PolicyDraft = Record<PolicyField, string | boolean>;
export const toDraft = (policy: DiscountPolicy): PolicyDraft =>
  Object.fromEntries(
    POLICY_KEYS.map((key) => [key, key === 'enabled' ? policy.enabled : String(policy[key])]),
  ) as PolicyDraft;

/** The draft as the PUT body, or the first problem, named like core names it. */
export function policyBody(
  draft: PolicyDraft,
): { body: Omit<DiscountPolicy, 'id' | 'created_at'> } | { problem: string } {
  const body: Record<string, number | boolean> = { enabled: draft.enabled === true };
  for (const field of POLICY_FIELDS) {
    const text = String(draft[field.key]).trim();
    const value = Number(text);
    const decimals = text.includes('.') ? text.split('.')[1].length : 0;
    // Two limits depend on other fields: the win-back days span, and Tier 2 above Tier 1.
    const min =
      field.key === 'winback_max_days'
        ? Number(draft.winback_inactive_days) + 1
        : field.key === 'tier2_spend_ron'
          ? Number(draft.tier1_spend_ron)
          : field.min;
    const low = value < min || (value === min && !field.minAllowed);
    if (
      text === '' ||
      !Number.isFinite(value) ||
      decimals > field.decimals ||
      low ||
      value > field.max
    )
      return {
        problem: `${field.label} must be ${field.minAllowed ? 'at least' : 'above'} ${min} and at most ${field.max}${field.decimals ? ', with at most 2 decimals' : ', a whole number'}.`,
      };
    body[field.key] = value;
  }
  return { body: body as Omit<DiscountPolicy, 'id' | 'created_at'> };
}

export const show = (field: FieldSpec | undefined, value: number | boolean) =>
  typeof value === 'boolean'
    ? value
      ? 'on'
      : 'off'
    : field?.unit === 'RON'
      ? ron(value)
      : field?.unit === '%'
        ? `${value}%`
        : `${value} ${field?.unit ?? ''}`.trim();

/** What a save would change, for the confirmation: label, old value, new value. */
export function policyChanges(
  policy: DiscountPolicy,
  body: Omit<DiscountPolicy, 'id' | 'created_at'>,
) {
  return POLICY_KEYS.filter((key) => Number(policy[key]) !== Number(body[key])).map((key) => {
    const field = POLICY_FIELDS.find((f) => f.key === key);
    return {
      key,
      label: field?.label ?? 'Discounts',
      from: show(field, policy[key]),
      to: show(field, body[key]),
    };
  });
}

// Warnings of a rider report (services/python/unter/analytics/rider_checks.py).
export const WARNING_TITLES: Record<string, string> = {
  budget_pace: 'The monthly budget is filling up',
  budget_blocking: 'The budget blocked riders in the latest discount run',
  loose_thresholds: 'Many riders reach a loyalty tier',
  winback_unused: 'Win-back discounts are rarely used',
  cap_binding: 'The per-trip cap limits most discounts',
  reservation_slack: 'The budget reservation is much larger than what is spent',
  policy_off: 'Discounts are switched off while riders qualify',
};
const METRIC_LABELS: Record<string, string> = {
  reserved_share: 'reserved share',
  projected_spend: 'projected spend',
  projected_share: 'projected share',
  ran_at: 'run at',
  winback_blocked: 'win-back riders blocked',
  loyalty_blocked: 'loyalty riders blocked',
  rode: 'riders',
  tier1: 'Tier 1',
  tier2: 'Tier 2',
  tiered_share: 'tiered share',
  median_spend: 'median spend',
  tier1_spend_ron: 'Tier 1 from',
  tier2_spend_ron: 'Tier 2 from',
  used_share: 'used share',
  discounted_trips: 'discounted trips',
  cap_hits: 'cap hits',
  cap_hit_rate: 'cap hit rate',
  avg_discount: 'average discount',
  projected_share_of_reserved: 'projected share of reserved',
  policy_id: 'policy version',
  winback_eligible: 'win-back eligible riders',
  last_month_tier1: 'Tier 1 riders last month',
  last_month_tier2: 'Tier 2 riders last month',
};
const MONEY = new Set([
  'budget',
  'reserved',
  'spent',
  'remaining',
  'projected_spend',
  'median_spend',
  'avg_discount',
  'tier1_spend_ron',
  'tier2_spend_ron',
]);
// One fixed format, as in the report email: thousands separated, 2 decimals.
const RON = new Intl.NumberFormat('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const ron = (value: number | null | undefined) =>
  value == null ? '—' : `${RON.format(Number(value))} RON`;
export const month = (value: string) =>
  new Date(`${value}T12:00:00Z`).toLocaleDateString(undefined, { month: 'short', year: 'numeric' });
export function metricText(key: string, value: string | number | boolean | null): string {
  const label = METRIC_LABELS[key] ?? key.replaceAll('_', ' ');
  if (value == null) return `${label} —`;
  if (key === 'month' && typeof value === 'string') return `${label} ${month(value)}`;
  if (key === 'kind') return value === 'winback' ? 'win-back' : String(value);
  if (key === 'ran_at' && typeof value === 'string')
    return `${label} ${new Date(value).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}`;
  if (typeof value === 'number' && /_(share|rate)$|_share_of_/.test(key))
    return `${label} ${Math.round(value * 100)}%`;
  if (typeof value === 'number' && MONEY.has(key)) return `${label} ${ron(value)}`;
  return `${label} ${value}`;
}
export const warningTitle = (warning: Warning) => WARNING_TITLES[warning.id] ?? warning.id;
export const warningText = (warning: Warning) =>
  Object.entries(warning.metrics)
    .map(([key, value]) => metricText(key, value))
    .join(', ');
